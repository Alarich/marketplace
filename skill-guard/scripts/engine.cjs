'use strict';

const ENGINE_VERSION = 2;
const REMINDERS_PER_ITEM = 3;

// The label shown next to a guard's name: the first argument of the start
// command (`/prepare foo`, or a skill called with args `foo`) when it is a
// plain word. Guards are generic; nothing here knows any workflow.
const LABEL = /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/;

function labelFrom(args) {
  const first = String(args || '').trim().split(/\s+/)[0];
  return LABEL.test(first) ? first : undefined;
}

// Leading NAME=value words. Values may be empty, quoted or escaped.
const ASSIGNMENTS = String.raw`(?:[A-Za-z_][A-Za-z0-9_]*\+?=(?:"(?:[^"\\]|\\.)*"|'[^']*'|\\.|[^\s"'\\])*\s+)*`;

function commandStartsWith(command, words) {
  const operators = /\\.|"(?:[^"\\]|\\.)*"|'[^']*'|(\|\||&&|;)/gs;
  if (Array.from(command.matchAll(operators)).some((match) => match[1])) return false;
  const escaped = words.trim().split(/\s+/).map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
  // A pipe, &, redirection or the end of a subshell also ends the last word. Not a process
  // substitution, which joins it, nor < or > after digits, which are then a file descriptor.
  const redirect = /(?:^|\s)\d+\s*$/.test(words) ? '' : '|[<>](?![<>]?\\(|\\s*$)';
  return new RegExp(`^\\s*(?:\\(\\s*)*${ASSIGNMENTS}(?:npx\\s+)?${escaped}(?:\\s|$|[|&)]${redirect})`, 'is').test(command);
}

function splitBashStages(command) {
  const stages = [];
  let current = '';
  let quote = null;
  // Open parentheses, and the state outside each "$(...)" being read. Inside one the
  // shell parses afresh: quotes and heredocs there are not the outer string's.
  let parens = 0;
  const outer = [];
  let arithmetic = 0; // the parenthesis count that $(( or (( opened at
  const heredocs = [];
  const text = String(command);
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '\\' && quote !== "'") {
      if (text[i + 1] !== '\n') current += ch + (text[i + 1] ?? '');
      i++;
      continue;
    }
    if (quote === '"' && ch === '$' && text[i + 1] === '(') {
      outer.push([parens, arithmetic]);
      parens = arithmetic = 0;
      quote = null;
      current += ch;
      continue;
    }
    if (quote) {
      if (ch === quote) quote = null;
      // Keep the outer string in one piece for commandStartsWith.
      if (ch !== '"' || !outer.length) current += ch;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      if (ch !== '"' || !outer.length) current += ch;
      continue;
    }
    if (ch === '#' && text[i - 1] !== '"' && (!current || /\s$/.test(current))) {
      const end = text.indexOf('\n', i + 1);
      i = end === -1 ? text.length : end - 1;
      continue;
    }
    if (ch === '(') {
      parens++;
      if (!arithmetic && text[i + 1] === '(') arithmetic = parens;
    } else if (ch === ')' && parens) {
      if (parens === arithmetic) arithmetic = 0;
      if (--parens === 0 && outer.length) {
        [parens, arithmetic] = outer.pop();
        quote = '"';
      }
    } else if (ch === ')') {
      // A case label. Move its parenthesis first, so the label is not read as a command.
      current = `)${current}`;
      continue;
    }
    if (!arithmetic && ch === '<' && text[i + 1] === '<' && text[i - 1] !== '<' && text[i + 2] !== '<') {
      const heredoc = text.slice(i).match(/^<<(-?)[ \t]*(?:"([^"\n]*)"|'([^'\n]*)'|([^\s;|&<>()]+))/);
      if (heredoc) heredocs.push({ delimiter: (heredoc[2] ?? heredoc[3] ?? heredoc[4]).replace(/^\\/, ''), tabs: heredoc[1] === '-' });
    }
    const newline = ch === '\n';
    if (!outer.length && (newline || ch === ';' || (ch === '&' && text[i + 1] === '&'))) {
      stages.push(current);
      current = '';
      if (ch === '&') i++;
    } else {
      current += ch;
    }
    if (newline) {
      while (heredocs.length && i < text.length) {
        const end = text.indexOf('\n', i + 1);
        let line = text.slice(i + 1, end === -1 ? text.length : end);
        if (heredocs[0].tabs) line = line.replace(/^\t+/, '');
        // `EOF)` also ends a heredoc inside parentheses. Read on from the `)`.
        const { delimiter } = heredocs[0];
        if (parens && delimiter && line.startsWith(`${delimiter})`)) {
          heredocs.length = 0;
          i = (end === -1 ? text.length : end) - line.length + delimiter.length - 1;
          break;
        }
        if (line === delimiter) heredocs.shift();
        i = end === -1 ? text.length : end;
      }
    }
  }
  stages.push(current);
  return stages.map((stage) => stage.trim()).filter(Boolean);
}

function bareName(name) {
  const trimmed = String(name).trim().replace(/^\//, '');
  return trimmed.slice(trimmed.lastIndexOf(':') + 1);
}

function skillCandidates(name) {
  const trimmed = String(name).trim();
  return Array.from(new Set([`/${trimmed}`, `/${bareName(trimmed)}`]));
}

function startsWord(text, entry) {
  const prefix = String(entry).trim();
  if (!text.startsWith(prefix)) return false;
  return text.length === prefix.length || /\s/.test(text[prefix.length]);
}

function reqKind(req) {
  return Object.prototype.hasOwnProperty.call(req, 'bash') ? 'bash' : 'skill';
}

function reqName(req) {
  return Object.prototype.hasOwnProperty.call(req, 'bash') ? req.bash : req.skill;
}

function isDone(req, phase) {
  return req.at !== null && req.at >= phase.startTurn;
}

function createEngine(guards) {
  let turn = 0;
  let open = new Map();

  function guardByName(name) {
    return guards.find((guard) => guard.name === name);
  }

  function startPhase(guardName, change) {
    const guard = guardByName(guardName);
    if (!guard) return;
    open.set(guardName, {
      guard: guardName,
      change,
      startTurn: turn,
      fingerprint: guard.fingerprint,
      configuredFingerprint: guard.configuredFingerprint,
      requirements: guard.rule.require_after_change.map((req) => ({
        kind: reqKind(req), name: reqName(req), invocable: req.invocable || reqName(req), at: null, pending: false, reminded: 0,
      })),
      transitionsSeen: [],
    });
  }

  function openWithGuards() {
    return Array.from(open.values()).map((phase) => ({ phase, guard: guardByName(phase.guard) })).filter((item) => item.guard);
  }

  function seeTransition(phase, transition) {
    if (!phase.transitionsSeen.includes(transition)) phase.transitionsSeen.push(transition);
  }

  function slashTransitions(matches) {
    for (const { phase, guard } of openWithGuards()) {
      for (const transition of guard.rule.block_until_required) {
        if (typeof transition === 'string' && matches(transition)) seeTransition(phase, transition);
      }
    }
  }

  function creditSkill(name) {
    const called = String(name).trim();
    const bare = bareName(called);
    for (const phase of open.values()) {
      for (const req of phase.requirements) {
        if (req.kind !== 'skill') continue;
        // A bare event is ambiguous, but still recorded by older hooks and
        // slash prompts. When both sides name a plugin, require that name.
        const expected = String(req.invocable || req.name).trim();
        if (called.includes(':') && expected.includes(':') ? called === expected : bareName(expected) === bare) {
          req.pending = true;
        }
      }
    }
  }

  function starts(matches, change, onlyNew = false) {
    for (const guard of guards) {
      if (onlyNew && open.has(guard.name)) continue;
      if (guard.rule.start.some(matches)) startPhase(guard.name, change);
    }
  }

  function recordPrompt(text) {
    const trimmed = String(text).trim();
    const matches = (entry) => startsWord(trimmed, entry);
    slashTransitions(matches);
    if (trimmed.startsWith('/')) creditSkill(trimmed.slice(1).split(/\s/)[0]);
    starts(matches, labelFrom(trimmed.split(/\s+/).slice(1).join(' ')));
  }

  // read: Codex read the skill's file. Reading it again is not a new start.
  function recordSkill(name, args, read = false) {
    const candidates = skillCandidates(name);
    const matches = (entry) => candidates.some((candidate) => startsWord(candidate, entry));
    slashTransitions(matches);
    creditSkill(name);
    starts(matches, labelFrom(args), read);
  }

  function recordBash(command) {
    const stages = splitBashStages(command);
    const matches = (words) => stages.some((stage) => [words, `./${words}`].some((form) => commandStartsWith(stage, form)));
    for (const { phase, guard } of openWithGuards()) {
      for (const req of phase.requirements) {
        if (req.kind === 'bash' && matches(req.name)) req.at = turn;
      }
      for (const transition of guard.rule.block_until_required) {
        if (typeof transition !== 'string' && matches(transition.bash)) seeTransition(phase, transition.bash);
      }
    }
  }

  function recordTurn() {
    for (const phase of open.values()) {
      for (const req of phase.requirements) {
        if (req.pending) { req.at = turn; req.pending = false; }
      }
    }
    turn++;
  }

  function apply(event) {
    if (!event || typeof event !== 'object') return;
    if (event.kind === 'prompt') recordPrompt(event.text || '');
    else if (event.kind === 'skill') recordSkill(event.name || '', event.args, event.read === true);
    else if (event.kind === 'bash') recordBash(event.command || '');
    else if (event.kind === 'turn') recordTurn();
  }

  function availableRequirements(phase, guard) {
    return phase.requirements.filter((req) => guard.rule.require_after_change.some(
      (available) => reqKind(available) === req.kind && reqName(available) === req.name,
    ));
  }

  function evaluate() {
    const reports = [];
    for (const guard of guards) {
      const phase = open.get(guard.name);
      if (!phase) continue;
      const missing = availableRequirements(phase, guard).filter((req) => !isDone(req, phase));
      const due = missing.filter((req) => (req.reminded || 0) < REMINDERS_PER_ITEM);
      if (due.length > 0) {
        reports.push({
          guard: guard.name,
          change: phase.change,
          missing: due.map((req) => ({ kind: req.kind, name: req.name, invocable: req.invocable })),
          ranBefore: phase.transitionsSeen.slice(),
          enforce: Boolean(guard.rule.enforce),
        });
      } else if (missing.length === 0 && (phase.transitionsSeen.length > 0 || guard.rule.block_until_required.length === 0)) {
        open.delete(guard.name);
      }
    }
    return reports;
  }

  function markReminded(reports) {
    for (const report of reports) {
      const phase = open.get(report.guard);
      if (!phase) continue;
      for (const req of phase.requirements) {
        if (report.missing.some((item) => item.kind === req.kind && item.name === req.name)) req.reminded = (req.reminded || 0) + 1;
      }
    }
  }

  function formatStatus() {
    const plain = (value) => String(value).replace(/[\u0000-\u001f\u007f-\u009f]/g, '');
    const tracked = openWithGuards();
    if (tracked.length === 0) return 'No tracked phases yet.';
    const lines = [];
    for (const { phase, guard } of tracked) {
      lines.push(`- ${phase.guard}${phase.change ? ` (${plain(phase.change)})` : ''}`);
      lines.push(`  started: turn ${phase.startTurn}`);
      for (const req of availableRequirements(phase, guard)) {
        let status = isDone(req, phase) ? 'called' : 'missing';
        if (status === 'missing' && (req.reminded || 0) >= REMINDERS_PER_ITEM) status += `, ${REMINDERS_PER_ITEM} reminders sent, quiet until the skill is called again`;
        lines.push(`  ${req.kind}:${plain(req.invocable)}: ${status}${req.pending ? ' (pending)' : ''}`);
      }
      if (phase.transitionsSeen.length) lines.push(`  ran before: ${phase.transitionsSeen.map(plain).join(', ')}`);
    }
    return lines.join('\n');
  }

  function serialize() {
    return JSON.parse(JSON.stringify({ version: ENGINE_VERSION, turn, phases: Array.from(open.values()) }));
  }

  function restore(obj) {
    turn = 0;
    open = new Map();
    const wellFormed = (phase) => phase && Array.isArray(phase.requirements) && Array.isArray(phase.transitionsSeen);
    if (!obj || obj.version !== ENGINE_VERSION || !Array.isArray(obj.phases) || !obj.phases.every(wellFormed)) return false;
    turn = Number(obj.turn) || 0;
    for (const phase of JSON.parse(JSON.stringify(obj.phases))) open.set(phase.guard, phase);
    return true;
  }

  return {
    apply,
    startPhase,
    recordPrompt,
    recordSkill,
    recordBash,
    recordTurn,
    evaluate,
    markReminded,
    phases: () => Array.from(open.values()),
    dropPhase: (guardName) => { open.delete(guardName); },
    serialize,
    restore,
    formatStatus,
  };
}

module.exports = {
  ENGINE_VERSION,
  ASSIGNMENTS,
  REMINDERS_PER_ITEM,
  createEngine,
  splitBashStages,
  skillCandidates,
  bareName,
  labelFrom,
  commandStartsWith,
};
