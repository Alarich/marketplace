'use strict';

const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { resolveRequirements } = require('../../skill-guard/scripts/resolve.cjs');

const roots = [];
process.on('exit', () => { for (const root of roots) fs.rmSync(root, { recursive: true, force: true }); });

function writeFile(file, body = '') {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, typeof body === 'string' ? body : JSON.stringify(body));
}

function setup() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'skill-guard-resolve-'));
  roots.push(root);
  const home = path.join(root, 'home');
  const cwd = path.join(root, 'project');
  const install = (plugin, skill) => {
    const dir = path.join(home, '.claude', 'plugins', 'cache', 'market', plugin, '1.0.0');
    writeFile(path.join(dir, 'skills', skill, 'SKILL.md'));
    return [{ scope: 'user', installPath: dir }];
  };
  const plugins = { 'on@market': install('on', 'on-skill'), 'off@market': install('off', 'off-skill') };
  install('unlisted', 'unlisted-skill');
  writeFile(path.join(home, '.claude', 'plugins', 'installed_plugins.json'), { version: 2, plugins });
  writeFile(path.join(home, '.claude', 'settings.json'), {
    enabledPlugins: { 'on@market': true, 'off@market': false, 'unlisted@market': true },
  });
  fs.mkdirSync(cwd, { recursive: true });
  return { root, home, cwd };
}

const rule = (...items) => ({ start: ['/x'], block_until_required: [], require_after_change: items });

// Skills resolve through an enabled plugin install; disabled or not installed ones are dropped.
{
  const { home, cwd } = setup();
  const result = resolveRequirements(rule(
    { skill: 'on-skill' }, { skill: 'on:on-skill' }, { skill: 'off-skill' }, { skill: 'unlisted-skill' }, { skill: 'other:on-skill' },
  ), cwd, home, { PATH: '' });
  assert.deepEqual(result.rule.require_after_change, [
    { skill: 'on-skill', invocable: 'on:on-skill' },
    { skill: 'on:on-skill', invocable: 'on:on-skill' },
  ]);
  assert.deepEqual(result.dropped.map((d) => d.name), ['off-skill', 'unlisted-skill', 'other:on-skill']);
  assert.equal(result.active, true);
}

// Bash resolves by project file or executable on PATH; all dropped means inactive.
{
  const { root, home, cwd } = setup();
  const bin = path.join(root, 'bin');
  writeFile(path.join(bin, 'fixture-tool'), '#!/bin/sh\n');
  writeFile(path.join(bin, 'notexec'));
  fs.chmodSync(path.join(bin, 'fixture-tool'), 0o755);
  const reqs = rule({ bash: 'devtools/validate --keep-going' }, { bash: 'fixture-tool verify' }, { bash: 'notexec x' });
  assert.equal(resolveRequirements(rule({ bash: 'devtools/validate' }), cwd, home, { PATH: '' }).active, false);
  writeFile(path.join(cwd, 'devtools', 'validate'), '#!/bin/sh\n');
  assert.equal(resolveRequirements(rule({ bash: 'devtools/validate' }), cwd, home, { PATH: '' }).active, false);
  fs.chmodSync(path.join(cwd, 'devtools', 'validate'), 0o755);
  const result = resolveRequirements(reqs, cwd, home, { PATH: bin });
  assert.deepEqual(result.rule.require_after_change, [{ bash: 'devtools/validate --keep-going' }, { bash: 'fixture-tool verify' }]);
  assert.deepEqual(result.dropped, [{ kind: 'bash', name: 'notexec x' }]);
}

{
  const { home, cwd } = setup();
  const plugin = path.join(home, '.claude', 'plugins', 'cache', 'market', 'on', '1.0.0');
  writeFile(path.join(plugin, '.claude-plugin', 'plugin.json'), { skills: ['./extra', './direct'] });
  writeFile(path.join(plugin, 'extra', 'extra-skill', 'SKILL.md'));
  writeFile(path.join(plugin, 'direct', 'SKILL.md'));
  const requested = rule({ skill: 'on:on-skill' }, { skill: 'on:extra-skill' }, { skill: 'on:direct' });
  assert.deepEqual(resolveRequirements(requested, cwd, home, {}).rule.require_after_change.map((req) => req.invocable), [
    'on:on-skill', 'on:extra-skill', 'on:direct',
  ]);
  writeFile(path.join(plugin, '.claude-plugin', 'plugin.json'), { skills: './extra' });
  assert.deepEqual(resolveRequirements(requested, cwd, home, {}).dropped, [{ kind: 'skill', name: 'on:direct' }]);
}

{
  const { home, cwd } = setup();
  const executable = path.join(cwd, 'tools', 'verify');
  writeFile(executable, '#!/bin/sh\n');
  fs.chmodSync(executable, 0o755);
  assert.equal(resolveRequirements(rule({ bash: 'verify' }), cwd, home, { PATH: 'tools' }).active, true);
  fs.renameSync(executable, path.join(cwd, 'tools', 'verify here'));
  for (const command of ['"./tools/verify here" --all', "'./tools/verify here'", './tools/verify\\ here']) {
    assert.equal(resolveRequirements(rule({ bash: command }), cwd, home, { PATH: '' }).active, true, command);
  }
}

// Assignments are skipped and an unquoted ~ or $HOME is expanded, as the shell would.
{
  const { home, cwd } = setup();
  const executable = path.join(home, 'bin', 'check');
  writeFile(executable, '#!/bin/sh\n');
  fs.chmodSync(executable, 0o755);
  for (const command of ['~/bin/check', '$HOME/bin/check --all', '"${HOME}/bin/check"', '"$HOME"/bin/check', 'CI=1 X="a b" ~/bin/check', 'CI= check']) {
    assert.equal(resolveRequirements(rule({ bash: command }), cwd, home, { PATH: path.dirname(executable) }).active, true, command);
  }
  for (const command of ["'~/bin/check'", '~/bin/other', 'CI=1']) {
    assert.equal(resolveRequirements(rule({ bash: command }), cwd, home, { PATH: '' }).active, false, command);
  }
}

// Copilot: a failed skill listing keeps the requirement; a listing without the skill drops it.
{
  const { root, home, cwd } = setup();
  const copilot = path.join(root, 'bin', 'copilot');
  const other = path.join(root, 'other');
  fs.mkdirSync(other);
  writeFile(copilot, '#!/bin/sh\nexit 1\n');
  fs.chmodSync(copilot, 0o755);
  const env = { COPILOT_CLI: '1', PATH: `${path.dirname(copilot)}:/usr/bin:/bin` };
  const requested = rule({ skill: 'example-workflow:check' });
  assert.deepEqual(resolveRequirements(requested, cwd, home, env).rule.require_after_change,
    [{ skill: 'example-workflow:check', invocable: 'example-workflow:check' }]);
  writeFile(copilot, '#!/bin/sh\necho "[]"\n');
  assert.equal(resolveRequirements(requested, other, home, env).active, false);
}

{
  const { root, home, cwd } = setup();
  const profile = path.join(root, 'profile');
  fs.renameSync(path.join(home, '.claude'), profile);
  writeFile(path.join(profile, 'skills', 'personal', 'SKILL.md'));
  const index = path.join(profile, 'plugins', 'installed_plugins.json');
  const installed = JSON.parse(fs.readFileSync(index, 'utf8'));
  installed.plugins['on@market'][0].installPath = path.join(profile, 'plugins', 'cache', 'market', 'on', '1.0.0');
  writeFile(index, installed);
  const requested = rule({ skill: 'on:on-skill' }, { skill: 'personal' });
  const result = resolveRequirements(requested, cwd, home, { CLAUDE_CONFIG_DIR: profile });
  assert.deepEqual(result.rule.require_after_change.map(({ invocable }) => invocable), ['on:on-skill', 'personal']);
}

// Codex: enabled plugins from config.toml, personal and repository skills, never Claude's.
{
  const { root, home } = setup();
  const repo = path.join(root, 'project');
  const cwd = path.join(repo, 'deep');
  const codex = path.join(root, 'codex');
  fs.mkdirSync(path.join(repo, '.git'));
  fs.mkdirSync(cwd);
  for (const plugin of ['on', 'off', 'gone']) writeFile(path.join(codex, 'plugins', 'cache', 'm', plugin, '0.1.0', 'skills', `${plugin}-skill`, 'SKILL.md'));
  writeFile(path.join(codex, 'config.toml'), [
    '[plugins."on@m"]', 'enabled = true', '', '[plugins."off@m"]', 'enabled = false', '', '[other]', 'enabled = false', '',
  ].join('\n'));
  writeFile(path.join(home, '.agents', 'skills', 'mine', 'SKILL.md'));
  writeFile(path.join(repo, '.agents', 'skills', 'ours', 'SKILL.md'));
  const requested = rule(...['on-skill', 'on:on-skill', 'other:on-skill', 'off:off-skill', 'gone:gone-skill', 'mine', 'ours'].map((skill) => ({ skill })));
  const result = resolveRequirements(requested, cwd, home, { CODEX_THREAD_ID: 't', CODEX_HOME: codex, PATH: '' });
  assert.deepEqual(result.rule.require_after_change.map(({ invocable }) => invocable), ['on:on-skill', 'on:on-skill', 'mine', 'ours']);
  assert.deepEqual(result.dropped.map(({ name }) => name), ['other:on-skill', 'off:off-skill', 'gone:gone-skill']);
}

console.log('resolve tests: ok');
