'use strict';

const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');
const { createHash, randomUUID } = require('crypto');
const { createEngine } = require('./engine.cjs');
const { loadConfig, fingerprint } = require('./config.cjs');
const { resolveRequirements } = require('./resolve.cjs');
const { userRules, dataDir, isCopilot, isCodex } = require('./paths.cjs');

const STATE_VERSION = 1;
const ITEM_MAX = 80;
const TEXT_MAX = 2000;
const DROPS_MAX = 10;

const home = () => process.env.HOME || require('os').homedir();

function sessionsDir(data) {
  return path.join(data || dataDir(), 'sessions');
}

function sessionPaths(sessionId, data) {
  if (typeof sessionId !== 'string' || !sessionId || /[^A-Za-z0-9_-]/.test(sessionId)) throw new Error('invalid session_id');
  const dir = sessionsDir(data);
  return { dir, log: path.join(dir, `${sessionId}.events.jsonl`), state: path.join(dir, `${sessionId}.state.json`) };
}

function emptyState() {
  return { version: STATE_VERSION, position: 0, engine: null, drops: [] };
}

function openRegular(file, flags) {
  const existing = fs.lstatSync(file, { throwIfNoEntry: false });
  if (existing && !existing.isFile()) throw new Error('session path is not a regular file');
  const { O_NOFOLLOW = 0, O_NONBLOCK = 0 } = fs.constants;
  const fd = fs.openSync(file, flags | O_NOFOLLOW | O_NONBLOCK, 0o600);
  try {
    if (!fs.fstatSync(fd).isFile()) throw new Error('session path is not a regular file');
    return fd;
  } catch (error) {
    fs.closeSync(fd);
    throw error;
  }
}

function readState(file) {
  let fd;
  try {
    fd = openRegular(file, fs.constants.O_RDONLY);
  } catch (error) {
    if (error.code === 'ENOENT') return emptyState();
    throw error;
  }
  try {
    const state = JSON.parse(fs.readFileSync(fd, 'utf8'));
    return state && state.version === STATE_VERSION && Array.isArray(state.drops)
      && Number.isSafeInteger(state.position) && state.position >= 0 ? state : emptyState();
  } catch (error) {
    if (error instanceof SyntaxError) return emptyState();
    throw error;
  } finally {
    fs.closeSync(fd);
  }
}

function writeState(file, state) {
  const tmp = `${file}.${randomUUID()}.tmp`;
  const fd = fs.openSync(tmp, 'wx', 0o600);
  try {
    try {
      fs.writeFileSync(fd, JSON.stringify(state));
    } finally {
      fs.closeSync(fd);
    }
    fs.renameSync(tmp, file);
  } catch (error) {
    fs.rmSync(tmp, { force: true });
    throw error;
  }
}

function resolveGuards(config, cwd) {
  return config.guards.map((guard) => {
    const resolved = resolveRequirements(guard.rule, cwd, home());
    return {
      name: guard.name, ...resolved, fingerprint: fingerprint(resolved.rule),
      configuredFingerprint: fingerprint(guard.rule),
    };
  });
}

function sameRule(phase, guard) {
  if (phase.configuredFingerprint !== undefined) return phase.configuredFingerprint === guard.configuredFingerprint;
  // An older phase recorded only resolved requirements. Retain it when
  // that complete list matches the current configuration.
  try {
    const [oldStart, oldRequirements, oldTransitions, oldEnforce] = JSON.parse(phase.fingerprint);
    const [start, requirements, transitions, enforce] = JSON.parse(guard.configuredFingerprint);
    return JSON.stringify([oldStart, oldTransitions, oldEnforce]) === JSON.stringify([start, transitions, enforce])
      && JSON.stringify(oldRequirements.map(({ invocable, ...req }) => req)) === JSON.stringify(requirements);
  } catch {
    return false;
  }
}

function dropStalePhases(engine, guards, config, drops) {
  for (const phase of engine.phases()) {
    const guard = guards.find((candidate) => candidate.name === phase.guard);
    let reason;
    if (!guard) reason = config.disabled.some((item) => item.name === phase.guard) ? 'guard-disabled' : 'guard-removed';
    else if (!sameRule(phase, guard)) reason = 'rule-changed';
    if (!reason) {
      phase.configuredFingerprint = guard.configuredFingerprint;
      continue;
    }
    engine.dropPhase(phase.guard);
    drops.unshift({ guard: phase.guard, change: phase.change || null, reason });
  }
  drops.splice(DROPS_MAX);
}

function hashPrefix(fd, position) {
  const hash = createHash('sha256');
  const buffer = Buffer.alloc(Math.min(position, 65536));
  let offset = 0;
  while (offset < position) {
    const count = fs.readSync(fd, buffer, 0, Math.min(buffer.length, position - offset), offset);
    if (!count) throw new Error('session log shortened during read');
    hash.update(buffer.subarray(0, count));
    offset += count;
  }
  return hash;
}

function readNewEvents(fd, position, hash) {
  const size = fs.fstatSync(fd).size;
  let buffer = Buffer.alloc(Math.max(size - position, 0));
  let read = 0;
  while (read < buffer.length) {
    const count = fs.readSync(fd, buffer, read, buffer.length - read, position + read);
    if (!count) break;
    read += count;
  }
  buffer = buffer.subarray(0, read);
  const end = buffer.lastIndexOf(0x0a) + 1;
  const events = [];
  for (const line of buffer.subarray(0, end).toString('utf8').split('\n')) {
    if (!line) continue;
    try {
      events.push(JSON.parse(line));
    } catch {
      continue;
    }
  }
  hash.update(buffer.subarray(0, end));
  return { events, position: position + end };
}

const oneLine = (value, max = ITEM_MAX) => String(value).replace(/[\u0000-\u001f\u007f-\u009f]/g, '').slice(0, max);

function formatBlock(result) {
  const lines = [`Guard "${result.guard}"${result.change ? ` (${oneLine(result.change)})` : ''}: required after this skill is used, not called yet:`];
  for (const item of result.missing) {
    lines.push(item.kind === 'skill' ? `- skill ${oneLine(item.invocable || item.name)}` : `- bash \`${oneLine(item.name)}\``);
  }
  if (result.ranBefore.length) lines.push(`Ran before the missing steps: ${result.ranBefore.map((item) => oneLine(item)).join(', ')}`);
  lines.push('This is a mandatory rule based on skill usage expectations. Call the missing steps before ending.');
  return lines.join('\n');
}

function reminderOutput(results) {
  const shown = [];
  let text = '';
  const ordered = [...results.filter((result) => result.enforce), ...results.filter((result) => !result.enforce)];
  for (const result of ordered) {
    let visible = result;
    let block = formatBlock(visible);
    if (!text && block.length > TEXT_MAX) {
      visible = { ...result, missing: [], ranBefore: [] };
      for (const item of result.missing) {
        visible.missing.push(item);
        const candidate = formatBlock(visible);
        if (candidate.length > TEXT_MAX) {
          visible.missing.pop();
          break;
        }
        block = candidate;
      }
    }
    const joined = text ? `${text}\n\n${block}` : block;
    if (text && joined.length > TEXT_MAX) break;
    text = joined;
    shown.push(visible);
  }
  if (!shown.length) return { output: '', shown };
  // Codex has only this one way to go on after a turn.
  const output = isCodex() || shown.some((result) => result.enforce)
    ? { decision: 'block', reason: text }
    : { hookSpecificOutput: { hookEventName: 'Stop', additionalContext: text } };
  return { output: `${JSON.stringify(output)}\n`, text, shown };
}

function projectDirectory(input) {
  return (isCopilot() && process.env.COPILOT_PROJECT_DIR)
    || (!isCodex() && process.env.CLAUDE_PROJECT_DIR) || (typeof input.cwd === 'string' && input.cwd) || process.cwd();
}

function stop(input) {
  const cwd = projectDirectory(input);
  const paths = sessionPaths(input.session_id ?? (isCopilot() ? input.sessionId : undefined));
  const config = loadConfig(cwd, userRules());
  if (config.off) return '';
  const guards = resolveGuards(config, cwd);
  fs.mkdirSync(paths.dir, { recursive: true, mode: 0o700 });
  fs.chmodSync(paths.dir, 0o700);
  const dirFd = fs.openSync(paths.dir, 'r');
  try {
    const lock = spawnSync(path.join(__dirname, 'session-lock.sh'), { stdio: [dirFd, 'ignore', 'ignore'] });
    if (lock.status !== 0) return '';
    return stopLocked(paths, config, guards, cwd, input.stop_hook_active === true || input.stopHookActive === true);
  } finally {
    fs.closeSync(dirFd);
  }
}

function stopLocked(paths, config, guards, cwd, continuation) {
  let state = readState(paths.state);
  const { O_RDWR, O_APPEND, O_CREAT } = fs.constants;
  const logFd = openRegular(paths.log, O_RDWR | O_APPEND | O_CREAT);
  const engine = createEngine(guards.filter((guard) => guard.active));
  try {
    const log = fs.fstatSync(logFd, { bigint: true });
    const identity = `${log.dev}:${log.ino}`;
    if (BigInt(state.position) > log.size || (state.log && state.log !== identity)) state = emptyState();
    let prefix = hashPrefix(logFd, state.position);
    if (state.prefix && state.prefix !== prefix.copy().digest('hex')) {
      state = emptyState();
      prefix = hashPrefix(logFd, 0);
    }
    state.log = identity;
    if (!engine.restore(state.engine)) {
      state.position = 0;
      prefix = hashPrefix(logFd, 0);
    }
    dropStalePhases(engine, guards, config, state.drops);

    const last = Buffer.alloc(1);
    if (log.size && fs.readSync(logFd, last, 0, 1, Number(log.size - 1n)) && last[0] !== 0x0a) {
      fs.writeSync(logFd, '\n');
    }
    fs.writeSync(logFd, '{"kind":"turn"}\n');
    const { events, position } = readNewEvents(logFd, state.position, prefix);
    for (const event of events) engine.apply(event);
    state.position = position;
    state.prefix = prefix.digest('hex');
  } finally {
    fs.closeSync(logFd);
  }
  const results = engine.evaluate();
  const { output, text, shown } = reminderOutput(
    isCopilot() && continuation ? results.filter((result) => !result.enforce) : results
  );
  engine.markReminded(shown);
  delete state.advisory;
  const advisoryOnly = isCopilot() && shown.length > 0 && !shown.some((result) => result.enforce);
  if (advisoryOnly) {
    state.advisory = { text, created: Date.now(), context: advisoryContext(cwd, guards) };
  }

  state.engine = engine.serialize();
  writeState(paths.state, state);
  return advisoryOnly ? '' : output;
}

function advisoryContext(cwd, guards) {
  return JSON.stringify([path.resolve(cwd), guards.map((guard) => [guard.name, guard.fingerprint])]);
}

// Called by the prompt appender while it holds the session lock.
function copilotPrompt([sessionId, action, cwd]) {
  if (!isCopilot()) return '';
  const paths = sessionPaths(sessionId);
  const state = readState(paths.state);
  const queued = state.advisory;
  if (!queued) return '';
  delete state.advisory;
  writeState(paths.state, state);
  if (action !== 'deliver' || typeof queued.text !== 'string' || queued.text.length > TEXT_MAX
      || !Number.isFinite(queued.created) || Date.now() - queued.created > 24 * 60 * 60 * 1000) return '';
  const config = loadConfig(cwd, userRules());
  if (config.off || queued.context !== advisoryContext(cwd, resolveGuards(config, cwd))) return '';
  const fd = openRegular(paths.log, fs.constants.O_RDONLY);
  try {
    const log = fs.fstatSync(fd, { bigint: true });
    if (log.size !== BigInt(state.position) || state.log !== `${log.dev}:${log.ino}`
        || state.prefix !== hashPrefix(fd, state.position).digest('hex')) return '';
  } finally {
    fs.closeSync(fd);
  }
  return `${JSON.stringify({ additionalContext: queued.text })}\n`;
}

function status(args) {
  const option = (name) => {
    const index = args.indexOf(`--${name}`);
    return index === -1 ? undefined : args[index + 1];
  };
  const cwd = option('cwd') || process.cwd();
  const paths = sessionPaths(option('session'), option('data'));
  const config = loadConfig(cwd, userRules());
  const state = readState(paths.state);
  const guards = resolveGuards(config, cwd);
  const engine = createEngine(guards.filter((guard) => guard.active));
  engine.restore(state.engine);

  const lines = ['skill-guard status, as of the last turn end', '', 'Tiers:'];
  for (const tier of config.tiers) {
    const found = tier.error ? `parse error: ${tier.error}` : tier.found ? 'loaded' : 'absent';
    lines.push(`- ${tier.source}: ${tier.path} (${tier.ignored ? 'ignored: no user rules file' : found})`);
  }
  if (config.legacyNotice) lines.push('', config.legacyNotice);
  if (config.off) lines.push('', `skill-guard is off: no rules file at ${config.tiers[0].path}. The skill-guard skill explains how to create one.`);
  lines.push('', 'Guards:');
  if (!config.guards.length) lines.push('- none loaded');
  for (const guard of config.guards) {
    const shadowed = config.shadowed.filter((item) => item.name === guard.name && item.by === guard.source).map((item) => item.source);
    const resolved = guards.find((item) => item.name === guard.name);
    lines.push(`- ${guard.name} (${guard.source}: ${guard.path})${shadowed.length ? `, shadows ${shadowed.join(', ')}` : ''}${resolved.active ? '' : ', inactive: no requirement available here'}`);
  }
  for (const item of config.invalid) lines.push(`- skipped ${item.name} (${item.source}): ${item.reason}`);
  for (const item of config.disabled.filter((d) => !config.guards.some((g) => g.name === d.name))) lines.push(`- disabled ${item.name} (${item.source})`);
  for (const item of config.ignoredEnforce) lines.push(`- ignored enforce on ${item.name} (${item.source} tier cannot enable blocking)`);
  const unavailable = guards.flatMap((guard) => guard.dropped.map((item) => `- ${guard.name}: ${item.kind} ${item.name}`));
  if (unavailable.length) lines.push('', 'Not available here:', ...unavailable);
  if (state.drops.length) {
    lines.push('', 'Dropped phases:', ...state.drops.map((drop) => `- ${drop.guard}${drop.change ? ` (${drop.change})` : ''}: ${drop.reason}`));
  }
  return `${[...lines.map((line) => oneLine(line, Infinity)), '', 'Phases:', engine.formatStatus()].join('\n')}\n`;
}

function main() {
  const [command, ...args] = process.argv.slice(2);
  if (command === 'status') return status(args);
  if (command === 'copilot-prompt') return copilotPrompt(args);
  if (command === 'stop') return stop(JSON.parse(fs.readFileSync(0, 'utf8') || '{}'));
  throw new Error(`unknown command: ${command}`);
}

let output = '';
try {
  output = main();
} catch (err) {
  if (process.argv[2] === 'status') {
    process.stderr.write(`skill-guard status: ${err.message}\n`);
    process.exitCode = 1;
  } else if (process.env.SKILL_GUARD_DEBUG) {
    process.stderr.write(`skill-guard: ${err && err.stack ? err.stack : err}\n`);
  }
}
process.stdout.write(output);
