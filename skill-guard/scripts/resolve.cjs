'use strict';

const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');
const { isCopilot, isCodex } = require('./paths.cjs');
const { ASSIGNMENTS } = require('./engine.cjs');

const LEADING_ASSIGNMENTS = new RegExp(`^\\s*${ASSIGNMENTS}`, 's');
const HOME_PREFIX = /^(?:~|("?)(?:\$HOME|\$\{HOME\}))(?=[/"])/;

function readJson(file) {
  let fd;
  try {
    fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NONBLOCK);
    if (!fs.fstatSync(fd).isFile()) return undefined;
    return JSON.parse(fs.readFileSync(fd, 'utf8'));
  } catch {
    return undefined;
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
  }
}

function isFile(file) {
  try {
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function isExecutable(file) {
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return isFile(file);
  } catch {
    return false;
  }
}

function settingsFiles(cwd, claudeDir) {
  return [
    path.join(cwd, '.claude', 'settings.local.json'),
    path.join(cwd, '.claude', 'settings.json'),
    path.join(claudeDir, 'settings.json'),
  ];
}

function isEnabled(key, settings) {
  for (const file of settings) {
    const map = file && file.enabledPlugins;
    if (map && Object.prototype.hasOwnProperty.call(map, key)) return map[key] === true;
  }
  return false;
}

function pluginSkillDirs(cwd, claudeDir) {
  const index = readJson(path.join(claudeDir, 'plugins', 'installed_plugins.json'));
  const settings = settingsFiles(cwd, claudeDir).map(readJson);
  const dirs = [];
  for (const [key, installs] of Object.entries((index && index.plugins) || {})) {
    if (!Array.isArray(installs) || !isEnabled(key, settings)) continue;
    const plugin = key.split('@')[0];
    for (const install of installs) {
      if (!install || typeof install.installPath !== 'string') continue;
      const scoped = install.scope === 'user'
        || (typeof install.projectPath === 'string' && path.resolve(install.projectPath) === path.resolve(cwd));
      if (!scoped) continue;
      const root = path.resolve(install.installPath);
      dirs.push({ plugin, dir: path.join(root, 'skills') });
      const configured = readJson(path.join(root, '.claude-plugin', 'plugin.json'))?.skills;
      for (const relative of Array.isArray(configured) ? configured : [configured]) {
        if (typeof relative !== 'string' || (relative !== '.' && !relative.startsWith('./'))
            || relative.split('/').includes('..')) continue;
        try {
          const dir = fs.realpathSync(path.resolve(root, relative));
          const realRoot = fs.realpathSync(root);
          if (dir !== realRoot && !dir.startsWith(realRoot + path.sep)) continue;
          dirs.push({ plugin, dir, direct: dir === realRoot ? plugin : path.basename(dir) });
        } catch {
          continue;
        }
      }
    }
  }
  return dirs;
}

function resolveSkill(name, cwd, claudeDir, pluginDirs) {
  const colon = name.lastIndexOf(':');
  const plugin = colon === -1 ? undefined : name.slice(0, colon);
  const bare = name.slice(colon + 1);
  if (!plugin) {
    for (const root of [path.join(cwd, '.claude', 'skills'), path.join(claudeDir, 'skills')]) {
      if (isFile(path.join(root, bare, 'SKILL.md'))) return bare;
    }
  }
  for (const entry of pluginDirs()) {
    if (plugin && entry.plugin !== plugin) continue;
    if (isFile(path.join(entry.dir, bare, 'SKILL.md'))
        || (entry.direct === bare && isFile(path.join(entry.dir, 'SKILL.md')))) return `${entry.plugin}:${bare}`;
  }
  return undefined;
}

function bashResolves(command, cwd, home, env) {
  const run = command.replace(LEADING_ASSIGNMENTS, '');
  const inHome = HOME_PREFIX.test(run);
  const word = run.replace(HOME_PREFIX, '$1').match(/^(?:"(?:[^"\\]|\\.)*"|'[^']*'|\\.|[^\s"'\\])+/s)?.[0];
  const text = word?.replace(/"((?:[^"\\]|\\.)*)"|'([^']*)'|\\(.)/gs,
    (_, double, single, escaped) => double === undefined ? single ?? escaped : double.replace(/\\(["\\`$\n])/g, '$1'));
  if (!text) return false;
  const first = inHome ? home + text : text;
  if (isExecutable(path.resolve(cwd, first))) return true;
  if (first.includes('/')) return false;
  return String(env.PATH || '').split(path.delimiter).some((dir) => dir && isExecutable(path.resolve(cwd, dir, first)));
}

const copilotCatalogs = new Map();

function copilotCatalog(cwd, env) {
  if (!copilotCatalogs.has(cwd)) {
    const root = env.COPILOT_PLUGIN_ROOT || env.CLAUDE_PLUGIN_ROOT;
    const plugin = root && path.isAbsolute(root) ? ['--plugin-dir', root] : [];
    const result = spawnSync('copilot', [...plugin, 'skill', 'list', '--json'], {
      cwd, env: { ...env, COPILOT_AUTO_UPDATE: 'false' }, encoding: 'utf8',
      timeout: 1500, maxBuffer: 2 * 1024 * 1024,
    });
    let rows;
    if (result.status === 0) {
      try { rows = JSON.parse(result.stdout); } catch { /* unavailable */ }
    }
    copilotCatalogs.set(cwd, Array.isArray(rows) ? rows : undefined);
  }
  return copilotCatalogs.get(cwd);
}

function catalogPlugin(location) {
  if (typeof location !== 'string' || !path.isAbsolute(location)) return undefined;
  let dir = path.dirname(location);
  for (let depth = 0; depth < 8 && dir !== path.dirname(dir); depth++, dir = path.dirname(dir)) {
    for (const relative of ['.plugin/plugin.json', 'plugin.json', '.github/plugin/plugin.json', '.claude-plugin/plugin.json']) {
      const name = readJson(path.join(dir, relative))?.name;
      if (typeof name === 'string') return name;
    }
  }
  return undefined;
}

function resolveCopilotSkill(name, cwd, home, env) {
  const copilotHome = path.resolve(cwd, env.COPILOT_HOME || path.join(home, '.copilot'));
  const settings = [path.join(copilotHome, 'settings.json'), path.join(cwd, '.github', 'copilot', 'settings.json')];
  const disabled = new Set(settings.flatMap((file) => {
    const names = readJson(file)?.disabledSkills;
    return Array.isArray(names) ? names.filter((item) => typeof item === 'string').map((item) => item.toLowerCase()) : [];
  }));
  const bare = name.slice(name.lastIndexOf(':') + 1);
  if (disabled.has(name.toLowerCase()) || disabled.has(bare.toLowerCase())) return undefined;
  if (!name.includes(':')) {
    const roots = [
      path.join(cwd, '.github', 'skills'), path.join(cwd, '.agents', 'skills'),
      path.join(cwd, '.claude', 'skills'), path.join(copilotHome, 'skills'), path.join(home, '.agents', 'skills'),
    ];
    if (roots.some((root) => isFile(path.join(root, bare, 'SKILL.md')))) return bare;
  }
  const plugin = name.includes(':') ? name.slice(0, name.lastIndexOf(':')) : undefined;
  const catalog = copilotCatalog(cwd, env);
  // A slow or failed listing does not show that the skill is missing.
  if (!catalog) return name;
  for (const row of catalog) {
    if (!row || row.enabled !== true || row.name !== bare) continue;
    if (!plugin || (row.source === 'plugin' && catalogPlugin(row.path) === plugin)) return name;
  }
  return undefined;
}

// Codex keeps its plugin switches in config.toml as [plugins."name@marketplace"] tables.
function codexPlugins(codexHome) {
  let text;
  try {
    text = fs.readFileSync(path.join(codexHome, 'config.toml'), 'utf8');
  } catch {
    return [];
  }
  const found = [];
  let current;
  for (const line of text.split('\n')) {
    if (/^\s*\[/.test(line)) {
      const table = line.match(/^\s*\[\s*plugins\s*\.\s*["']([^"'@]+)@([^"']+)["']\s*\]/);
      current = table ? { plugin: table[1], market: table[2], enabled: true } : undefined;
      if (current) found.push(current);
    } else if (current && /^\s*enabled\s*=\s*false\b/.test(line)) {
      current.enabled = false;
    }
  }
  return found.filter((item) => item.enabled);
}

function resolveCodexSkill(name, cwd, home, env) {
  const codexHome = path.resolve(cwd, env.CODEX_HOME || path.join(home, '.codex'));
  const colon = name.lastIndexOf(':');
  const plugin = colon === -1 ? undefined : name.slice(0, colon);
  const bare = name.slice(colon + 1);
  if (!plugin) {
    // Codex looks in every folder from the working directory up to the repository's root.
    const roots = [path.join(home, '.agents', 'skills'), path.join(codexHome, 'skills'), '/etc/codex/skills'];
    for (let dir = path.resolve(cwd); ; dir = path.dirname(dir)) {
      roots.push(path.join(dir, '.agents', 'skills'), path.join(dir, '.codex', 'skills'));
      if (fs.existsSync(path.join(dir, '.git')) || dir === path.dirname(dir)) break;
    }
    if (roots.some((root) => isFile(path.join(root, bare, 'SKILL.md')))) return bare;
  }
  for (const item of codexPlugins(codexHome)) {
    if (plugin && item.plugin !== plugin) continue;
    const cache = path.join(codexHome, 'plugins', 'cache', item.market, item.plugin);
    let versions = [];
    try { versions = fs.readdirSync(cache); } catch { /* not installed */ }
    if (versions.some((version) => isFile(path.join(cache, version, 'skills', bare, 'SKILL.md')))) return `${item.plugin}:${bare}`;
  }
  return undefined;
}

function resolveRequirements(rule, cwd, home, env = process.env) {
  const claudeDir = path.resolve(cwd, env.CLAUDE_CONFIG_DIR || path.join(home, '.claude'));
  const copilot = isCopilot(env);
  const codex = !copilot && isCodex(env);
  let catalog;
  const pluginDirs = () => (catalog ??= pluginSkillDirs(cwd, claudeDir));
  const kept = [];
  const dropped = [];
  for (const req of rule.require_after_change) {
    if (typeof req.bash === 'string') {
      if (bashResolves(req.bash, cwd, home, env)) kept.push(req);
      else dropped.push({ kind: 'bash', name: req.bash });
      continue;
    }
    const invocable = copilot
      ? resolveCopilotSkill(req.skill, cwd, home, env)
      : codex ? resolveCodexSkill(req.skill, cwd, home, env)
      : resolveSkill(req.skill, cwd, claudeDir, pluginDirs);
    if (invocable) kept.push({ skill: req.skill, invocable });
    else dropped.push({ kind: 'skill', name: req.skill });
  }
  return { rule: { ...rule, require_after_change: kept }, dropped, active: kept.length > 0 };
}

module.exports = { resolveRequirements };
