"""Decide whether a shell command waits out a clock instead of checking something.

waits_on_clock(command) is the one entry point, shared by every harness. The
command is split into its simple commands and loops, and each is one of:

  INERT  does nothing worth waiting for (echo, cd, sleep itself)
  LOOK   only reads local state (ls, tail -5 log, grep)
  WORK   anything else, including whatever this file does not understand

A wait counts when it comes first or after a LOOK, from MIN_SECONDS. After WORK
it may be a settling time, so it counts from SETTLE_SECONDS. Polling, following a PID
and blocking locks need a short bound or a background call. Anything that does not parse is
allowed: a false block costs more than a missed one.
"""

import getopt
import re
from itertools import accumulate

MIN_SECONDS = 10
SETTLE_SECONDS = 60
POLL_SECONDS = 240  # a counted poll, such as the one keep_warm.py asks for
INERT, LOOK, WORK = 0, 1, 2
FOREVER = float("inf")
POLL = 1e300  # a check without a short bound, which a short timeout makes safe

UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
INERT_COMMANDS = set(
    ": cd clear date echo export false printf pwd seq set true".split()
)
LOOK_COMMANDS = set(
    "[ awk cat cut df du file free grep head jq ls pgrep ps rg sort stat tail test tr"
    " uniq uptime wc".split()
)
KILL_COMMANDS = {"kill", "killall", "pkill"}
EXITS = KILL_COMMANDS | {"break", "exit", "return"}
SHELLS = {"bash", "dash", "sh", "zsh"}
POWERSHELLS = {"powershell", "pwsh"}
# Commands that run the command in their arguments, with the options that take a value.
WRAPPERS = {
    "command": (),
    "env": ("-u", "-C", "-S"),
    "exec": ("-a",),
    "nice": ("-n",),
    "nohup": (),
    "stdbuf": ("-i", "-o", "-e"),
    "sudo": ("-u", "-g", "-C", "-D", "-h", "-p", "-R", "-T", "-U"),
    "time": ("-f", "-o"),
    "timeout": ("-k", "-s", "--kill-after", "--signal"),
    "wsl": ("-d", "-u", "--cd", "--distribution", "--user"),
}
UNSUPPORTED = {"case", "select", "function", "coproc"}
CLOSERS = {"do", "done", "then", "elif", "else", "fi", "esac", "}"}
ASSIGNMENT = re.compile(r"\w+\+?=")
NUMBER = r"(\d+(?:\.\d+)?)"
REDIRECT = re.compile(r"\d*(&>>?|>[>&|]?(?!\()|<<<|<<-?|<&|<>|<(?!\())")
OPERATOR = re.compile(r"&&|\|\||\|&|;;&?|;&|[;&|()]")
# One-line programs that do nothing but sleep: option, units per second, pattern.
PERL_SLEEP = ("-e", 1, re.compile(rf"\s*sleep[\s(]*{NUMBER}\s*\)?\s*;?\s*"))
INLINE = {
    "node": (
        "-e",
        1000,
        re.compile(
            r"\s*setTimeout\(\s*(?:\(\)\s*=>\s*(?:0|\{\s*\}|console\.log\([^()]*\))"
            r"|function\s*\(\)\s*\{\s*\})\s*,\s*" + NUMBER + r"\s*\)\s*;?\s*"
        ),
    ),
    "perl": PERL_SLEEP,
    "python": (
        "-c",
        1,
        re.compile(
            r"\s*(?:import time|from time import sleep)\s*[;\n]\s*(?:time\.)?sleep\("
            + NUMBER
            + r"\)\s*;?\s*(?:print\([^()]*\))?\s*"
        ),
    ),
    "ruby": PERL_SLEEP,
}


class Unparsed(Exception):
    """The command uses syntax this file does not follow."""


class Word(str):
    """A shell word without its quotes; `runs` when it holds a substitution.

    `scripts` are the commands in its substitutions.
    """

    runs = False
    scripts: tuple[str, ...] = ()


class Op(str):
    """A shell operator or redirect."""


def closing(text, i):
    """Index after the parenthesis that closes the one opened just before i."""
    depth = 1
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 1
        elif char == "'":
            i = text.find("'", i + 1)
            if i < 0:
                break
        elif char == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return i + 1
        i += 1
    raise Unparsed


def tokenize(text):
    """Split into Word and Op tokens, without comments and here-document bodies."""
    tokens, heredocs = [], []
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if char in " \t\r":
            i += 1
        elif text.startswith("\\\n", i):
            i += 2
        elif char == "#":
            end = text.find("\n", i)
            i = size if end < 0 else end
        elif char == "\n":
            tokens.append(Op(";"))
            i += 1
            for delimiter in heredocs:
                line = None
                while i < size and line != delimiter:
                    end = text.find("\n", i)
                    end = size if end < 0 else end
                    line, i = text[i:end].strip("\t"), end + 1
            heredocs = []
        else:
            redirect = REDIRECT.match(text, i)
            operator = redirect or OPERATOR.match(text, i)
            if operator:
                i = operator.end()
                tokens.append(Op(redirect[1] if redirect else operator[0]))
            if not operator or operator[0].lstrip("0123456789") in ("<<", "<<-"):
                while text[i : i + 1] in (" ", "\t"):
                    i += 1
                word, i = read_word(text, i)
                tokens.append(word)
                if operator:
                    heredocs.append(str(word))
    return tokens


def read_word(text, start):
    """Return the word at start and the index after it."""
    out, scripts, runs, quoted = [], [], False, False
    i, size = start, len(text)
    while i < size:
        char = text[i]
        if char == '"':
            quoted = not quoted
            i += 1
        elif char == "\\":
            escaped = text[i + 1 : i + 2]
            if quoted and escaped not in ("\\", '"', "$", "`", "\n"):
                out.append("\\")
            out.append(escaped.strip("\n"))
            i += 2
        elif text.startswith("$(", i) or (
            not quoted and text.startswith(("<(", ">("), i)
        ):
            end = closing(text, i + 2)
            out.append(text[i:end])
            if not text.startswith("$((", i):
                scripts.append(text[i + 2 : end - 1])
            runs, i = True, end
        elif char == "'" and not quoted or char == "`":
            end = text.find(char, i + 1)
            if end < 0:
                raise Unparsed
            if char == "`":
                out.append(text[i : end + 1])
                scripts.append(text[i + 1 : end])
                runs = True
            else:
                out.append(text[i + 1 : end])
            i = end + 1
        elif char in " \t\r\n;&|()<>" and not quoted:
            break
        else:
            out.append(char)
            i += 1
    if i == start or quoted:
        raise Unparsed
    word = Word("".join(out))
    word.runs, word.scripts = runs, tuple(scripts)
    return word, i


class Parser:
    """Turn a command into a list of (pipeline, in_background).

    A pipeline is a list of commands, each one of
    ("simple", words, reads_a_file, redirect targets),
    ("group", list), the same with "fallback" for what follows ||, ("loop", keyword, items, condition list, body list),
    ("if", lists), where every second list and the last one are branches, or
    ("other",).
    """

    def __init__(self, text):
        self.tokens = tokenize(text)
        self.at = 0

    def peek(self):
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def at_op(self, *operators):
        token = self.peek()
        return isinstance(token, Op) and token in operators

    def skip_newlines(self):
        while self.at_op(";"):
            self.at += 1

    def parse(self, *ends):
        """Parse up to a word or operator that ends this list, or the command's end."""
        parts = []
        while True:
            self.skip_newlines()
            token = self.peek()
            if token in (ends or (None,)):
                self.at += 1
                return parts
            if token is None:
                raise Unparsed
            try:
                parts += self.chain()
            except Unparsed:
                if ends:
                    raise
                # What came before is still known; the rest counts as work.
                return parts + [([("other",)], False)]

    def chain(self):
        """Parse pipelines joined by && and ||; a final & applies to all of them."""
        pipelines = [self.pipeline()]
        while self.at_op("&&", "||"):
            fallback = self.at_op("||")
            self.at += 1
            self.skip_newlines()
            pipeline = self.pipeline()
            if fallback:
                pipeline = [("group", [(pipeline, False)], "fallback")]
            pipelines.append(pipeline)
        background = self.at_op("&")
        if background:
            self.at += 1
        elif self.peek() is not None and not self.at_op(";", ")"):
            raise Unparsed
        return [(pipeline, background) for pipeline in pipelines]

    def pipeline(self):
        commands = [self.command()]
        while self.at_op("|", "|&"):
            self.at += 1
            self.skip_newlines()
            commands.append(self.command())
        return commands

    def command(self):
        while self.peek() == "!":
            self.at += 1
        token = self.peek()
        if token is None or token in UNSUPPORTED or token in CLOSERS:
            raise Unparsed
        self.at += 1
        if token == "(":
            node = ("group", self.parse(")"))
        elif token == "{":
            node = ("group", self.parse("}"))
        elif token in ("while", "until"):
            node = ("loop", str(token), [], self.parse("do"), self.parse("done"))
        elif token == "if":
            lists = []
            while self.tokens[self.at - 1] != "fi":
                after = ("elif", "else", "fi") if len(lists) % 2 else ("then",)
                if self.tokens[self.at - 1] == "else":
                    lists.append([])  # no condition
                    after = ("fi",)
                lists.append(self.parse(*after))
            node = ("if", lists)
        elif token == "for":
            if "do" not in self.tokens[self.at + 1 :]:
                raise Unparsed
            start, self.at = self.at, self.tokens.index("do", self.at + 1) + 1
            items = self.tokens[start : self.at - 1]
            node = ("loop", "for", items, [], self.parse("done"))
        else:
            self.at -= 1
            start = self.at
            words, reads, targets = self.arguments()
            if self.at == start or self.at_op("("):
                raise Unparsed
            return ("simple", words, reads, targets)
        self.arguments()  # redirects after a compound command
        return node

    def arguments(self):
        """Return the words up to the next operator, whether stdin is redirected, and the redirect targets."""
        words, reads, targets = [], False, []
        while self.peek() is not None:
            token = self.peek()
            if isinstance(token, Op):
                if not REDIRECT.fullmatch(token):
                    break
                self.at += 1
                target = self.peek()
                if not isinstance(target, Word):
                    raise Unparsed
                # `< <(command)` is a pipe, which can end before the command does.
                if not target.startswith(("<(", ">(")):
                    targets.append(target)
                reads = reads or token.startswith("<")
            else:
                words.append(token)
            self.at += 1
        return words, reads, targets


def duration(text):
    match = re.fullmatch(NUMBER + "([smhd]?)", text)
    return float(match[1]) * UNITS[match[2]] if match else None


def base(word):
    name = re.split(r"[/\\]", word)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def unwrap(words):
    """Strip assignments and wrappers. Return the inner words and any time limit."""
    limit = FOREVER
    while words:
        name = base(words[0])
        if name not in WRAPPERS:
            if not ASSIGNMENT.match(words[0]) or words[0].runs:
                break
            words = words[1:]
            continue
        words = words[1:]
        while words and words[0].startswith("-"):
            option, words = words[0], words[1:]
            if option == "--":
                break
            if option in WRAPPERS[name]:
                words = words[1:]
        if name == "timeout" and words:
            limit = min(limit, duration(words[0]) or FOREVER)
            words = words[1:]
    return words, limit


def script_of(words):
    """The script that a shell or PowerShell command runs with -c, if any."""
    name = base(words[0]) if words else ""
    takes_value = False
    for i, word in enumerate(words[1:], 2):
        if takes_value:  # the name after -o, as in `bash -euo pipefail -c`
            takes_value = False
            continue
        takes_value = name in SHELLS and bool(re.fullmatch(r"[-+][a-zA-Z]*[oO]", word))
        if name in SHELLS and re.fullmatch(r"-[a-z]*c", word):
            return words[i] if i < len(words) else None
        if name in SHELLS and not word.startswith(("-", "+")):
            return None
        if name in POWERSHELLS and word.lower() in ("-c", "-command"):
            return " ".join(words[i:])
    return None


def blocking_lock(args):
    """Only options before the lock belong to flock, not to the child command."""
    try:
        options, operands = getopt.getopt(
            args,
            "sxunw:E:oc:FhV",
            (
                "shared exclusive unlock nonblock timeout= conflict-exit-code= close "
                "command= no-fork verbose help version fcntl start= length="
            ).split(),
        )
    except getopt.GetoptError:
        return False
    wait = FOREVER
    for option, value in options:
        if option in "-n --nonblock -u --unlock -h --help -V --version".split():
            return False
        if option in ("-w", "--timeout"):
            try:
                wait = float(value)
            except ValueError:
                wait = FOREVER
    return bool(operands) and wait >= SETTLE_SECONDS


def follows(args):
    return any(re.fullmatch(r"-[0-9a-zA-Z]*[fF]\d*|--follow(=.*)?", a) for a in args)


def measure_simple(words, reads, piped):
    if not words:
        return 0, INERT
    name, args = base(words[0]), words[1:]
    if name == "flock":
        return (POLL, INERT) if blocking_lock(args) else (0, WORK)
    if (
        name == "tail"
        and follows(args)
        and any(a == "--pid" or a.startswith("--pid=") for a in args)
    ):
        return POLL, INERT
    if any(word.runs for word in words):
        return 0, WORK
    if name == "sleep":
        found = [FOREVER if a == "infinity" else duration(a) for a in args]
        return (sum(found), INERT) if found and None not in found else (0, LOOK)
    if name == "start-sleep":
        value = duration(args[-1]) if args else None
        scale = 1000 if any(a.lower().startswith("-m") for a in args) else 1
        return (value / scale, INERT) if value is not None else (0, LOOK)
    if name == "read":
        match = re.search(rf"(?:^| )-[a-z]*t ?{NUMBER}(?: |$)", " ".join(args))
        if match and not reads and not piped:
            return float(match[1]), INERT
        return 0, WORK
    if name == "tail":
        if follows(args):
            return (0, WORK) if piped else (FOREVER, INERT)
        return 0, LOOK
    inline = INLINE.get(name.rstrip("0123456789."))
    if inline and args[-2:-1] == [inline[0]]:
        _, scale, pattern = inline
        match = pattern.fullmatch(args[-1])
        return (float(match[1]) / scale, INERT) if match else (0, WORK)
    if name in INERT_COMMANDS:
        return 0, INERT
    return 0, LOOK if name in LOOK_COMMANDS else WORK


def repeats(items):
    """How often a for loop runs, or 1 when that is unknown."""
    words = [item for item in items[2:] if isinstance(item, Word)]
    match = re.fullmatch(
        r"\$\(seq (?:(\d+) )?(\d+)\)|\{(\d+)\.\.(\d+)\}", " ".join(words)
    )
    if match:
        first, last = int(match[1] or match[3] or 1), int(match[2] or match[4])
        return abs(last - first) + 1
    known = words and not any(re.search(r"[$`*?{]", word) for word in words)
    return len(words) if known else 1


def substitutions(word):
    """The command substitutions of a word, each as a parsed list."""
    try:
        return [Parser(script).parse() for script in getattr(word, "scripts", ())]
    except Unparsed:
        return [[([("other",)], False)]]


def words_of(node):
    """The words that the shell expands before it runs this node."""
    if node[0] == "simple":
        return node[1] + node[3]
    return node[2] if node[0] == "loop" else []


def simple_commands(parts):
    """The words of every simple command, also inside other commands."""
    for pipeline, _ in parts:
        for node in pipeline:
            if node[0] == "simple":
                yield unwrap(node[1])[0]
            inner = {"group": node[1:2], "loop": node[3:5], "if": node[1:2]}
            for part in inner.get(node[0], ()):
                for each in part if node[0] == "if" else [part]:
                    yield from simple_commands(each)
            for word in words_of(node):
                for each in substitutions(word):
                    yield from simple_commands(each)


def names(parts):
    """Every command name in a parsed list, also inside loops and groups."""
    for pipeline, _ in parts:
        for node in pipeline:
            if node[0] == "simple":
                words = unwrap(node[1])[0] or node[1]
                while words and ASSIGNMENT.match(words[0]):
                    words = words[1:]
                name = base(words[0]) if words else "true"
                yield "kill -0" if name == "kill" and words[1:2] == ["-0"] else name
                for word in words_of(node):
                    for inner in substitutions(word):
                        yield from names(inner)
            elif node[0] == "group":
                inner = list(names(node[1]))
                yield from inner
                # `test -f x || sleep 10` stops waiting once the test succeeds.
                if "fallback" in node and "sleep" in inner:
                    yield "break"
            elif node[0] == "loop":
                yield from names(node[3] + node[4])
            elif node[0] == "if":
                inner = [name for part in node[1] for name in names(part)]
                yield from inner
                # `if test -f x; then ...; else sleep 10; fi` stops waiting too.
                if "sleep" in inner:
                    yield "break"
            else:
                yield "?"


PROBES = (
    LOOK_COMMANDS
    | INERT_COMMANDS
    | {"[[", "kill -0", "tasklist", "sleep", "break", "continue", "exit", "return"}
)


# Commands that ask another machine. They can also do work there.
REMOTE = set("curl gh glab nc ping wget".split())


def asks_remote(variable, parts):
    """Whether a `for` loop repeats one remote question, not a call for each item."""
    used = re.compile(rf"\$\{{?{re.escape(variable)}\b")
    return not any(
        used.search(" ".join(words))
        for words in simple_commands(parts)
        if any(base(word) in REMOTE for word in words[:1])
    )


def counted(keyword, condition, body):
    """The variable and limit of a loop such as `while [ $i -lt 3 ]` that counts up, if it is one."""
    if keyword == "for" or len(condition) != 1 or len(condition[0][0]) != 1:
        return None
    node = condition[0][0][0]
    tests = "lt|le|ne" if keyword == "while" else "ge|gt|eq"
    match = node[0] == "simple" and re.fullmatch(
        rf"(?:test|\[\[?) \$\{{?(\w+)\}}? -({tests}) (\d+)(?: \]\]?)?",
        " ".join(node[1]),
    )
    if not match:
        return None
    step = re.compile(rf"{match[1]}=\$\(\(\s*\$?{match[1]}\s*\+\s*1\s*\)\)")
    for i, (pipeline, background) in enumerate(body):
        if (
            len(pipeline) == 1
            and not background
            and pipeline[0][0] == "simple"
            and any(step.fullmatch(word) for word in pipeline[0][1])
        ):
            # A `continue` before the step would skip it.
            if "continue" in names(body[:i]):
                return None
            return match[1], int(match[3]) + (match[2] in ("le", "gt"))
    return None


def measure_loop(keyword, items, condition, body):
    parts = condition + body
    waited, kind = measure(parts)
    commands = set(names(parts))
    count = counted(keyword, condition, body)
    if keyword != "for" and not count:
        if commands <= PROBES | REMOTE and "sleep" in commands:
            return (FOREVER if kind == INERT else POLL), INERT
        if waited >= POLL:
            return waited, kind
        # `read -t 5 line` takes input and `exec 3<>/dev/tcp/...` tries a port.
        # Any other wait here repeats without end.
        if waited and kind != WORK and not {"read", "exec"} & set(names(condition)):
            return (FOREVER if kind == INERT else POLL), INERT
        return 0, kind
    if waited >= POLL:
        return waited, kind
    # An early exit does not make a long poll safe.
    variable, rounds = count or (items[0], repeats(items))
    polls = EXITS & commands and asks_remote(variable, parts)
    asks = PROBES | REMOTE if polls else PROBES
    if commands <= asks and waited * rounds > POLL_SECONDS:
        return (waited * rounds if kind == INERT else POLL), INERT
    if kind == WORK or EXITS & commands:
        return 0, WORK
    # Short steps between looks are sampling, such as free once a second.
    if not waited or (kind == LOOK and waited < MIN_SECONDS):
        return 0, kind
    return waited * rounds, kind


def measure(parts):
    """Return (seconds waited, kind) for a list, without judging it."""
    total, kind = 0, INERT
    for pipeline, background in parts:
        found = [measure_node(node, len(pipeline) > 1) for node in pipeline]
        total += 0 if background else max(waited for waited, _ in found)
        kind = max([kind, WORK if background else INERT] + [k for _, k in found])
    return total, kind


def measure_node(node, piped=False):
    inner = [measure(part) for word in words_of(node) for part in substitutions(word)]
    waited, kind = measure_command(node, piped)
    return waited + sum(waited for waited, _ in inner), kind


def measure_command(node, piped=False):
    """Measure a command without the substitutions in its own words."""
    if node[0] == "group":
        return measure(node[1])
    if node[0] == "loop":
        return measure_loop(*node[1:])
    if node[0] == "if":
        found = [measure(part) for part in node[1]]
        # A branch comes after its own condition and the ones before it.
        tested = accumulate(w for w, _ in found[::2])
        waited = max(t + w for t, (w, _) in zip(tested, found[1::2], strict=True))
        return waited, max(kind for _, kind in found)
    if node[0] == "other":
        return 0, WORK
    words, limit = unwrap(node[1])
    script = script_of(words)
    if script is None:
        waited, kind = measure_simple(words, node[2], piped)
    else:
        waited, kind = measure(Parser(script).parse())
    return bounded(waited, limit), kind


def bounded(waited, limit):
    """A short timeout makes a poll, a PID watch or a lock wait safe."""
    if POLL <= waited < FOREVER:  # several polls add up to more than POLL
        return 0 if limit <= SETTLE_SECONDS else POLL
    return min(waited, limit)


class Judge:
    """Walk a command in order and remember what each wait comes after."""

    def __init__(self, parts):
        self.waited = 0
        self.worked = False
        # `recorder & sleep 90; kill %1` runs something for a set time.
        self.kills = bool(KILL_COMMANDS & set(names(parts)))
        self.asleep = 0  # longest `sleep N &`, which a later `wait` waits out
        self.jobs = False

    def after(self, waited, kind):
        """Record one command; True when its wait is long enough to block."""
        if waited >= POLL:
            return True
        self.waited += waited
        if self.worked:
            blocked = self.waited >= SETTLE_SECONDS and not self.kills
        else:
            blocked = self.waited >= MIN_SECONDS
        if kind != INERT:
            self.waited = 0
        self.worked = self.worked or kind == WORK
        return blocked

    def blocks(self, parts, limit=FOREVER):
        for pipeline, background in parts:
            words = [word for node in pipeline for word in words_of(node)]
            inner = [part for word in words for part in substitutions(word)]
            if not background and any(self.blocks(part, limit) for part in inner):
                return True
            if len(pipeline) == 1 and not background:
                if self.blocks_node(pipeline[0], limit):
                    return True
                continue
            # The substitutions of a foreground command were judged above.
            look = measure_node if background else measure_command
            found = [look(node, len(pipeline) > 1) for node in pipeline]
            waited = max(waited for waited, _ in found)
            kind = max(kind for _, kind in found)
            if background and kind == INERT:
                self.asleep = max(self.asleep, waited)
            elif background:
                self.jobs = True
                self.after(0, WORK)
            else:
                if kind == WORK and waited < POLL:
                    waited = 0
                if self.after(bounded(waited, limit), kind):
                    return True
        return False

    def blocks_node(self, node, limit):
        if node[0] == "group":
            return self.blocks(node[1], limit)
        if node[0] == "if":
            return self.blocks_if(node[1], limit)
        if node[0] == "simple":
            words, own_limit = unwrap(node[1])
            limit = min(limit, own_limit)
            script = script_of(words)
            if script is not None:
                return self.blocks(Parser(script).parse(), limit)
            if words and words[0] == "wait" and not self.jobs:
                return self.after(bounded(self.asleep, limit), INERT)
        waited, kind = measure_command(node)
        return self.after(bounded(waited, limit), kind)

    def blocks_if(self, lists, limit):
        """Only one branch runs, so the branches do not affect each other."""
        start, ends = self.state(), []
        for i, part in enumerate(lists):
            if self.blocks(part, limit):
                return True
            if i % 2:
                ends.append(self.state())
                self.waited, self.worked, self.asleep, self.jobs = start
            else:
                start = self.state()
        self.waited, self.worked, self.asleep, self.jobs = map(
            max, zip(*ends, strict=True)
        )
        return False

    def state(self):
        return self.waited, self.worked, self.asleep, self.jobs


def waits_on_clock(command):
    """True when the command should be blocked."""
    try:
        parts = Parser(command).parse()
        return Judge(parts).blocks(parts)
    except (Unparsed, RecursionError):
        return False
