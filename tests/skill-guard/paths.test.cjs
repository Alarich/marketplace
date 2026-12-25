'use strict';

const assert = require('node:assert/strict');
const { execFileSync } = require('child_process');
const path = require('path');
const { userRules, dataDir, isCopilot, isCodex } = require('../../skill-guard/scripts/paths.cjs');

const HOME = '/h';
const shell = (env) => execFileSync('bash', ['-c', '. "$0"; printf "%s\\n%s" "$SG_RULES" "$SG_DATA"', path.join(__dirname, '..', '..', 'skill-guard', 'scripts', 'paths.sh')], {
  env: { PATH: process.env.PATH, ...env }, encoding: 'utf8',
}).split('\n');

// Defaults, XDG, overrides, ~ expansion, relative values ignored, owned CLAUDE_PLUGIN_DATA only; shell and node agree.
for (const [env, rules, data] of [
  [{}, '/h/.config/ai-dev-tools/skill-guard/config.json', '/h/.local/share/ai-dev-tools/skill-guard'],
  [{ XDG_CONFIG_HOME: '/x/c', XDG_DATA_HOME: '/x/d' }, '/x/c/ai-dev-tools/skill-guard/config.json', '/x/d/ai-dev-tools/skill-guard'],
  [{ AI_DEV_TOOLS_CONFIG_HOME: '/o/c', XDG_CONFIG_HOME: '/x/c', AI_DEV_TOOLS_DATA_HOME: '~/d' }, '/o/c/skill-guard/config.json', '/h/d/skill-guard'],
  [{ AI_DEV_TOOLS_CONFIG_HOME: '  /o/c', AI_DEV_TOOLS_DATA_HOME: ' ~/d ' }, '/h/.config/ai-dev-tools/skill-guard/config.json', '/h/.local/share/ai-dev-tools/skill-guard'],
  [{ AI_DEV_TOOLS_CONFIG_HOME: '/o/c ', AI_DEV_TOOLS_DATA_HOME: '~/d ' }, '/o/c /skill-guard/config.json', '/h/d /skill-guard'],
  [{ XDG_CONFIG_HOME: '~/c', XDG_DATA_HOME: '~/d' }, '/h/.config/ai-dev-tools/skill-guard/config.json', '/h/.local/share/ai-dev-tools/skill-guard'],
  [{ AI_DEV_TOOLS_CONFIG_HOME: 'rel', XDG_CONFIG_HOME: 'rel2', CLAUDE_PLUGIN_DATA: '/p' }, '/h/.config/ai-dev-tools/skill-guard/config.json', '/h/.local/share/ai-dev-tools/skill-guard'],
  [{ CLAUDE_PLUGIN_DATA: '/plugins/skill-guard-inline' }, '/h/.config/ai-dev-tools/skill-guard/config.json', '/plugins/skill-guard-inline'],
  [{ CLAUDE_PLUGIN_DATA: '/plugins/skill-guard///' }, '/h/.config/ai-dev-tools/skill-guard/config.json', '/plugins/skill-guard///'],
  [{ CLAUDE_PLUGIN_DATA: '../skill-guard-inline' }, '/h/.config/ai-dev-tools/skill-guard/config.json', '/h/.local/share/ai-dev-tools/skill-guard'],
]) {
  const full = { HOME, ...env };
  assert.equal(userRules(full), rules, JSON.stringify(env));
  assert.equal(dataDir(full), data, JSON.stringify(env));
  assert.deepEqual(shell(full), [rules, data], `shell ${JSON.stringify(env)}`);
}

// Copilot hooks set both spellings. A CLAUDE_ path of its own means a nested Claude session.
for (const [env, copilot] of [
  [{ COPILOT_PLUGIN_DATA: '/c/skill-guard', CLAUDE_PLUGIN_DATA: '/c/skill-guard' }, true],
  [{}, true],
  [{ CLAUDE_PLUGIN_DATA: '/plugins/skill-guard-inline' }, false],
  [{ CLAUDE_PLUGIN_ROOT: '/r' }, false],
]) {
  const full = { HOME, COPILOT_CLI: '1', ...env };
  assert.equal(isCopilot(full), copilot, JSON.stringify(env));
  assert.equal(shell(full)[1], dataDir(full), JSON.stringify(env));
}

// Codex sets the unprefixed paths too. So does Copilot, but only for the root.
const codexHook = { CLAUDE_PLUGIN_ROOT: '/r', PLUGIN_ROOT: '/r', CLAUDE_PLUGIN_DATA: '/d/skill-guard-m', PLUGIN_DATA: '/d/skill-guard-m' };
for (const [env, codex] of [
  [codexHook, true],
  [{ ...codexHook, COPILOT_CLI: '1' }, true],
  [{ ...codexHook, PLUGIN_DATA: undefined }, false],
  [{ CLAUDE_PLUGIN_ROOT: '/r', CLAUDE_PLUGIN_DATA: '/d/skill-guard-m', CODEX_THREAD_ID: 't' }, false],
  [{ CODEX_THREAD_ID: 't' }, true],
  [{ CODEX_THREAD_ID: 't', COPILOT_CLI: '1' }, false],
  [{}, false],
]) {
  assert.equal(isCodex({ HOME, ...env }), codex, JSON.stringify(env));
}
assert.equal(dataDir({ HOME, ...codexHook }), '/d/skill-guard-m');

// Without HOME both sides use the account's home, and absolute homes need none.
const runnerHome = process.env.HOME;
delete process.env.HOME;
for (const env of [
  { AI_DEV_TOOLS_CONFIG_HOME: '/o/c', AI_DEV_TOOLS_DATA_HOME: '/o/d' },
  { XDG_CONFIG_HOME: '/x/c', CLAUDE_PLUGIN_DATA: '/plugins/skill-guard-inline' },
  { AI_DEV_TOOLS_CONFIG_HOME: '~/no-such-c', AI_DEV_TOOLS_DATA_HOME: '~/no-such-d' },
  { XDG_CONFIG_HOME: '/x/c' },
]) {
  assert.deepEqual(shell(env), [userRules(env), dataDir(env)], `no HOME ${JSON.stringify(env)}`);
}
if (runnerHome !== undefined) process.env.HOME = runnerHome;
// An empty HOME names no home: absolute homes still work, anything else stays off.
assert.deepEqual(shell({ HOME: '', AI_DEV_TOOLS_CONFIG_HOME: '/o/c', XDG_DATA_HOME: '/x/d' }), ['/o/c/skill-guard/config.json', '/x/d/ai-dev-tools/skill-guard']);
assert.deepEqual(shell({ HOME: '', AI_DEV_TOOLS_CONFIG_HOME: '/o/c' }), ['', '']);
assert.deepEqual(shell({ HOME: '' }), ['', '']);

console.log('paths tests: ok');
