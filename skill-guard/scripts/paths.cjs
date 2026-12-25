'use strict';

// Config and data locations, resolved like the other ai-dev-tools plugins
// (lib/aidt_paths.py) and scripts/paths.sh.

const os = require('os');
const path = require('path');

const APP_DIR = 'ai-dev-tools';
const PLUGIN = 'skill-guard';

function absoluteEnv(env, name, home) {
  let value = String(env[name] || '');
  if (name.startsWith('XDG_')) return path.isAbsolute(value) ? value : undefined;
  if (value === '~') value = home;
  else if (value.startsWith('~/')) value = path.join(home, value.slice(2));
  return path.isAbsolute(value) ? value : undefined;
}

function homes(env = process.env) {
  const home = env.HOME || os.homedir();
  const config = absoluteEnv(env, 'AI_DEV_TOOLS_CONFIG_HOME', home)
    || path.join(absoluteEnv(env, 'XDG_CONFIG_HOME', home) || path.join(home, '.config'), APP_DIR);
  const data = absoluteEnv(env, 'AI_DEV_TOOLS_DATA_HOME', home)
    || path.join(absoluteEnv(env, 'XDG_DATA_HOME', home) || path.join(home, '.local', 'share'), APP_DIR);
  return { home, config, data };
}

const userConfig = (env = process.env) => path.join(homes(env).config, PLUGIN, 'config.json');
const legacyUserRules = (env = process.env) => path.join(homes(env).config, PLUGIN, 'guards.json');
const userRules = userConfig;
const projectRules = (cwd) => path.join(cwd, '.claude', 'skill-guards.json');
// Copilot hooks get each CLAUDE_ path with an equal COPILOT_ one. A CLAUDE_ path
// alone or with another value belongs to Claude Code started from Copilot.
const isCopilot = (env = process.env) => env.COPILOT_CLI === '1'
  && ['PLUGIN_ROOT', 'PLUGIN_DATA'].every((key) => {
    const claude = env[`CLAUDE_${key}`];
    const copilot = env[`COPILOT_${key}`];
    return !claude || claude === copilot;
  });

// Codex hooks get each CLAUDE_ path with an equal unprefixed one. Copilot sets PLUGIN_ROOT
// too, but not PLUGIN_DATA. The agent's shell in Codex has only the thread's id.
const isCodex = (env = process.env) => !isCopilot(env) && (env.CLAUDE_PLUGIN_ROOT || env.CLAUDE_PLUGIN_DATA
  ? ['PLUGIN_ROOT', 'PLUGIN_DATA'].every((key) => env[key] && env[key] === env[`CLAUDE_${key}`])
  : Boolean(env.CODEX_THREAD_ID));

const dataDir = (env = process.env) => {
  const inherited = (isCopilot(env) ? env.COPILOT_PLUGIN_DATA : env.CLAUDE_PLUGIN_DATA) || '';
  const base = path.basename(inherited);
  const owned = path.isAbsolute(inherited) && (base === PLUGIN || base.startsWith(`${PLUGIN}-`));
  return owned ? inherited : path.join(homes(env).data, PLUGIN);
};

module.exports = { homes, userConfig, legacyUserRules, userRules, projectRules, dataDir, isCopilot, isCodex };
