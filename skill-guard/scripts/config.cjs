'use strict';

const fs = require('fs');
const path = require('path');
const { projectRules } = require('./paths.cjs');

const NAME = /^[a-z0-9][a-z0-9-]{0,39}$/;
const BOOLEANS = { enabled: true, enforce: false };
const RULE_FIELDS = ['start', 'require_after_change', 'block_until_required', 'enforce'];

const plain = (value) => String(value).replace(/[\u0000-\u001f\u007f-\u009f]/g, '');
const isObject = (value) => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
const isStrings = (value) => Array.isArray(value) && value.every((item) => typeof item === 'string');
const hasOnly = (value, key) => isObject(value) && Object.keys(value).length === 1 && typeof value[key] === 'string';
const SKILL = /^([a-z0-9][a-z0-9-]*:)?[a-z0-9][a-z0-9-]*$/i;
const isSlash = (item) => typeof item === 'string' && /^\/\S/.test(item);
const isBash = (item) => hasOnly(item, 'bash') && item.bash.trim() !== '';
const isRequirement = (item) => isBash(item) || (hasOnly(item, 'skill') && SKILL.test(item.skill));
const isTransition = (item) => isSlash(item) || isBash(item);
const isTombstone = (raw) => isObject(raw) && Object.keys(raw).length === 1 && raw.enabled === false;

// The user's rules file is the on-switch: without it nothing loads, not even
// a project's file. The project tier comes second and may not block.
function tierPaths(cwd, userRules) {
  const project = projectRules(cwd);
  return [
    { source: 'user', path: userRules },
    ...(path.resolve(project) === path.resolve(userRules) ? [] : [{ source: 'project', path: project }]),
  ];
}

function validateRule(raw) {
  if (!isObject(raw)) return { reason: 'entry is not an object' };
  if (!isStrings(raw.start) || raw.start.length === 0 || !raw.start.every(isSlash)) {
    return { reason: 'start must be a non-empty array of /-prefixed commands' };
  }
  if (!Array.isArray(raw.require_after_change) || !raw.require_after_change.every(isRequirement)) {
    return { reason: 'require_after_change must contain {"bash": "<command>"} or {"skill": "[plugin:]name"} items' };
  }
  if (!Array.isArray(raw.block_until_required) || !raw.block_until_required.every(isTransition)) {
    return { reason: 'block_until_required must contain /-prefixed commands or {"bash": "<command>"} items' };
  }
  const rule = {
    start: raw.start,
    require_after_change: raw.require_after_change,
    block_until_required: raw.block_until_required,
  };
  for (const [key, fallback] of Object.entries(BOOLEANS)) {
    if (key in raw && typeof raw[key] !== 'boolean') return { reason: `${key} must be a boolean` };
    rule[key] = key in raw ? raw[key] : fallback;
  }
  return { rule };
}

function readTier(tier, warn) {
  let config;
  try {
    config = JSON.parse(fs.readFileSync(tier.path, 'utf8'));
  } catch (err) {
    return err.code === 'ENOENT' ? { ...tier, found: false } : { ...tier, found: true, error: err.message };
  }
  if (!isObject(config)) return { ...tier, found: true, error: 'config root must be an object' };
  const unknownKeys = Object.keys(config).filter((k) => k !== 'guards').sort();
  if (warn) {
    for (const key of unknownKeys) {
      process.stderr.write(`warning: unknown config key '${plain(key)}' ignored\n`);
    }
  }
  if (!('guards' in config) || config.guards === undefined) {
    return { ...tier, found: true, guards: {}, unknownKeys };
  }
  if (!isObject(config.guards)) return { ...tier, found: true, error: '"guards" must be an object' };
  return { ...tier, found: true, guards: config.guards, unknownKeys };
}

function resolveUserTier(userRulesPath, legacyPath) {
  if (fs.existsSync(userRulesPath)) return { path: userRulesPath, legacy: false };
  const candidate = legacyPath || (
    path.basename(userRulesPath) === 'config.json'
      ? path.join(path.dirname(userRulesPath), 'guards.json')
      : null
  );
  if (candidate && candidate !== userRulesPath && fs.existsSync(candidate)) {
    return {
      path: candidate,
      legacy: true,
      notice: `skill-guard: reading legacy ${candidate}; fold it into ${userRulesPath} under "guards" and remove guards.json`,
    };
  }
  return { path: userRulesPath, legacy: false };
}

function loadConfig(cwd, userRules, opts = {}) {
  const warn = opts.warn !== false;
  const resolvedUser = resolveUserTier(userRules, opts.legacyUserRules);
  if (resolvedUser.notice && warn) {
    process.stderr.write(`${resolvedUser.notice}\n`);
  }
  const active = new Map();
  const out = {
    off: false,
    legacyNotice: resolvedUser.notice || null,
    tiers: [],
    shadowed: [],
    invalid: [],
    disabled: [],
    ignoredEnforce: [],
  };
  for (const tier of tierPaths(cwd, resolvedUser.path)) {
    if (out.off) {
      out.tiers.push({ ...tier, found: false, ignored: true });
      continue;
    }
    const { guards, ...status } = readTier(tier, warn);
    out.tiers.push(status);
    if (tier.source === 'user' && !status.found) out.off = true;
    for (const [name, raw] of Object.entries(guards || {})) {
      if (!NAME.test(name)) {
        out.invalid.push({ name, source: tier.source, reason: `name must match ${NAME.source}` });
        continue;
      }
      const { rule, reason } = isTombstone(raw) ? { rule: { enabled: false } } : validateRule(raw);
      if (!rule) {
        out.invalid.push({ name, source: tier.source, reason });
        continue;
      }
      if (rule.enforce && tier.source === 'project') {
        rule.enforce = false;
        out.ignoredEnforce.push({ name, source: tier.source });
      }
      const previous = active.get(name);
      if (previous) out.shadowed.push({ name, source: previous.source, by: tier.source });
      if (!rule.enabled) {
        active.delete(name);
        out.disabled.push({ name, source: tier.source });
        continue;
      }
      active.set(name, { name, rule, source: tier.source, path: tier.path });
    }
  }
  return { guards: [...active.values()], ...out };
}

function fingerprint(rule) {
  return JSON.stringify(RULE_FIELDS.map((field) => rule[field]));
}

module.exports = { plain, loadConfig, fingerprint, tierPaths, validateRule };
