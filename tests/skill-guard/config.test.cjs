'use strict';

const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { loadConfig, fingerprint } = require('../../skill-guard/scripts/config.cjs');

const roots = [];
process.on('exit', () => { for (const root of roots) fs.rmSync(root, { recursive: true, force: true }); });

const guard = (extra = {}) => ({
  start: ['/x-start'],
  require_after_change: [{ bash: 'devtools/validate' }],
  block_until_required: [{ bash: 'git push' }],
  ...extra,
});

function setup() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'skill-guard-config-'));
  roots.push(root);
  const user = path.join(root, 'config', 'skill-guard', 'config.json');
  const legacy = path.join(root, 'config', 'skill-guard', 'guards.json');
  const cwd = path.join(root, 'project');
  fs.mkdirSync(path.dirname(user), { recursive: true });
  fs.mkdirSync(path.join(cwd, '.claude'), { recursive: true });
  const write = (who, body) => fs.writeFileSync(
    who === 'user' ? user : who === 'legacy' ? legacy : path.join(cwd, '.claude', 'skill-guards.json'),
    typeof body === 'string' ? body : JSON.stringify(body),
  );
  return { root, user, legacy, cwd, write, load: (opts) => loadConfig(cwd, user, opts) };
}

// No user rules file: off, nothing loads, a project file is ignored.
{
  const { write, load } = setup();
  write('project', { guards: { prepare: guard() } });
  const config = load();
  assert.equal(config.off, true);
  assert.deepEqual(config.guards, []);
  assert.deepEqual(config.tiers.map((t) => [t.source, t.found, Boolean(t.ignored)]), [['user', false, false], ['project', false, true]]);
}

// Only the user's guards load: the plugin ships none.
{
  const { write, load } = setup();
  write('user', { guards: { prepare: guard(), publish: guard({ start: ['/a'] }) } });
  const config = load();
  assert.equal(config.off, false);
  assert.deepEqual(config.guards.map((g) => [g.name, g.source]), [['prepare', 'user'], ['publish', 'user']]);
}

// Project override replaces the user guard in place; the user one is reported shadowed.
{
  const { write, load } = setup();
  write('user', { guards: { prepare: guard(), publish: guard() } });
  write('project', { guards: { prepare: guard({ start: ['/p'] }) } });
  const config = load();
  const prepare = config.guards.find((g) => g.name === 'prepare');
  assert.equal(prepare.source, 'project');
  assert.deepEqual(prepare.rule, { ...guard({ start: ['/p'] }), enabled: true, enforce: false });
  assert.deepEqual(config.shadowed, [{ name: 'prepare', source: 'user', by: 'project' }]);
  assert.deepEqual(config.guards.map((g) => g.name), ['prepare', 'publish']);
}

// Tombstone disables without being invalid; a later full definition re-enables.
{
  const { write, load } = setup();
  write('user', { guards: { proposal: guard(), other: guard() } });
  write('project', { guards: { proposal: { enabled: false } } });
  const config = load();
  assert.deepEqual(config.guards.map((g) => g.name), ['other']);
  assert.deepEqual(config.disabled, [{ name: 'proposal', source: 'project' }]);
  assert.deepEqual(config.invalid, []);
}

// Invalid guards are skipped and reported; others in the same file load.
{
  const { write, load } = setup();
  write('user', {
    guards: {
      'no-start': guard({ start: undefined }),
      'no-slash': guard({ start: ['tool:prepare'] }),
      'bad-req': guard({ require_after_change: [{ npm: 'test' }] }),
      'path-skill': guard({ require_after_change: [{ skill: '../escape' }] }),
      'bad-bool': guard({ enforce: 'yes' }),
      Bad_Name: guard(),
      good: guard({ require_after_change: [{ skill: 'example-workflow:check-output' }] }),
    },
  });
  const config = load();
  assert.deepEqual(config.invalid.map((i) => i.name), ['no-start', 'no-slash', 'bad-req', 'path-skill', 'bad-bool', 'Bad_Name']);
  assert.match(config.invalid[0].reason, /start/);
  assert.match(config.invalid[5].reason, /name must match/);
  assert(config.guards.some((g) => g.name === 'good'));
}

// An unparsable user file reports the error but is still the on-switch; the project tier loads.
{
  const { write, load } = setup();
  write('user', '{ not json');
  write('project', { guards: { prepare: guard() } });
  const config = load();
  assert.equal(config.off, false);
  assert.ok(config.tiers.find((t) => t.source === 'user').error);
  assert.deepEqual(config.guards.map((g) => g.name), ['prepare']);
}

// enforce: honoured from the user tier, ignored and reported from the project tier.
{
  const { write, load } = setup();
  write('user', { guards: { prepare: guard({ enforce: true }) } });
  write('project', { guards: { other: guard({ enforce: true }) } });
  const config = load();
  assert.equal(config.guards.find((g) => g.name === 'prepare').rule.enforce, true);
  assert.equal(config.guards.find((g) => g.name === 'other').rule.enforce, false);
  assert.deepEqual(config.ignoredEnforce, [{ name: 'other', source: 'project' }]);
}

// Fingerprint changes with start, requirements, transitions and enforce only.
{
  const base = { ...guard(), enforce: false };
  for (const change of [{ start: ['/y'] }, { require_after_change: [] }, { block_until_required: [] }, { enforce: true }]) {
    assert.notEqual(fingerprint(base), fingerprint({ ...base, ...change }), JSON.stringify(change));
  }
  assert.equal(fingerprint(base), fingerprint({ ...base, enabled: true, unknown: 1 }));
}

// Empty {} config is valid (defaults to no guards); unknown keys warn without failing.
{
  const { write, load } = setup();
  write('user', {});
  const empty = load({ warn: false });
  assert.equal(empty.off, false);
  assert.deepEqual(empty.guards, []);
  assert.equal(empty.tiers[0].error, undefined);

  write('user', { bogus: 1, guards: {} });
  const withUnknown = load({ warn: false });
  assert.equal(withUnknown.tiers[0].error, undefined);
  assert.deepEqual(withUnknown.tiers[0].unknownKeys, ['bogus']);
}

// Legacy guards.json is read when config.json is absent, with a one-line notice.
{
  const { write, load, legacy } = setup();
  write('legacy', { guards: { prepare: guard() } });
  const config = load({ warn: false });
  assert.equal(config.off, false);
  assert.equal(config.guards.length, 1);
  assert.equal(config.tiers[0].path, legacy);
  assert.match(config.legacyNotice, /reading legacy/);
}

// Worked example in skills/skill-guard/references/configuration.md loads cleanly.
{
  const refPath = path.join(__dirname, '..', '..', 'skill-guard', 'skills', 'skill-guard', 'references', 'configuration.md');
  const refText = fs.readFileSync(refPath, 'utf8');
  const match = refText.match(/^```json[ \t]*\n([\s\S]*?)^```[ \t]*$/m);
  assert.ok(match, 'configuration.md must have a ```json worked example');
  const { write, load } = setup();
  write('user', match[1]);
  const config = load({ warn: false });
  assert.equal(config.tiers[0].error, undefined);
  assert.deepEqual(config.tiers[0].unknownKeys, []);
  assert.deepEqual(config.invalid, []);
  assert.equal(config.guards.length, 1);
}

// bin/skill-guard init creates 0700 data dir and config.json; doctor and paths succeed.
{
  const { execFileSync } = require('child_process');
  const bin = path.join(__dirname, '..', '..', 'skill-guard', 'bin', 'skill-guard');
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'skill-guard-cli-'));
  roots.push(root);
  const env = {
    ...process.env,
    AI_DEV_TOOLS_CONFIG_HOME: path.join(root, 'cfg'),
    AI_DEV_TOOLS_DATA_HOME: path.join(root, 'data'),
  };
  delete env.CLAUDE_PLUGIN_DATA;
  const initOut = execFileSync(bin, ['init'], { env, encoding: 'utf8' });
  assert.match(initOut, /created config:/);
  const cfgPath = path.join(root, 'cfg', 'skill-guard', 'config.json');
  const dataPath = path.join(root, 'data', 'skill-guard');
  assert.ok(fs.existsSync(cfgPath));
  assert.equal(fs.statSync(dataPath).mode & 0o777, 0o700);

  const pathsOut = execFileSync(bin, ['paths'], { env, encoding: 'utf8' });
  assert.match(pathsOut, new RegExp(`config: ${cfgPath.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`));

  const existingProbe = path.join(dataPath, '.doctor-write-test');
  fs.writeFileSync(existingProbe, 'preserve this\n');
  const doctorOut = execFileSync(bin, ['doctor'], { env, encoding: 'utf8' });
  assert.match(doctorOut, /ok config:/);
  assert.match(doctorOut, /ok keys changed from defaults: none \(all defaults\)/);
  assert.equal(fs.readFileSync(existingProbe, 'utf8'), 'preserve this\n');
  assert.deepEqual(fs.readdirSync(dataPath), ['.doctor-write-test']);

  const largeRequirement = `missing-command ${'x'.repeat(1_100_000)} sentinel`;
  fs.writeFileSync(cfgPath, JSON.stringify({ guards: {
    sample: guard({ require_after_change: [{ bash: largeRequirement }] }),
  } }));
  const status = execFileSync(bin, ['status', '--session', 'fixture-session', '--cwd', root], {
    env, encoding: 'utf8', maxBuffer: 2_000_000,
  });
  assert.ok(status.includes(largeRequirement));
  assert.match(status, /Phases:[\s\S]*\n$/);

  const projectFile = path.join(root, '.claude', 'skill-guards.json');
  fs.mkdirSync(path.dirname(projectFile));
  fs.writeFileSync(projectFile, '{broken');
  fs.writeFileSync(cfgPath, JSON.stringify({ guards: {
    sample: guard({ require_after_change: [{ bash: './missing-fixture' }] }),
  } }));
  const { spawnSync } = require('child_process');
  const doctor = spawnSync(bin, ['doctor'], { cwd: root, env, encoding: 'utf8' });
  assert.equal(doctor.status, 1, doctor.stderr);
  assert.ok(doctor.stdout.includes(`error config: ${projectFile}`));
  assert.match(doctor.stdout, /warn not available here: sample: bash \.\/missing-fixture/);

  // A repository's rules file must not reach the terminal as escape sequences.
  for (const text of ['{"\\u001b[2Jkey":1,"guards":{"\\u001b[2J\\nok":{}}}', '\u001b[2J{']) {
    fs.writeFileSync(projectFile, text);
    const { stdout, stderr } = spawnSync(bin, ['doctor'], { cwd: root, env, encoding: 'utf8' });
    assert.doesNotMatch(stdout + stderr, /\u001b|^ok (?!config|keys|guards|dependency|writable)/m);
  }

  const legacy = path.join(path.dirname(cfgPath), 'guards.json');
  const original = fs.readFileSync(cfgPath, 'utf8');
  fs.renameSync(cfgPath, legacy);
  assert.match(execFileSync(bin, ['init'], { env, encoding: 'utf8' }), /legacy config remains active/);
  assert.equal(fs.existsSync(cfgPath), false);
  assert.equal(fs.readFileSync(legacy, 'utf8'), original);
}

console.log('config tests: ok');
