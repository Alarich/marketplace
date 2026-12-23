'use strict';

const assert = require('node:assert/strict');
const { createEngine, ENGINE_VERSION, REMINDERS_PER_ITEM, skillCandidates } = require('../../skill-guard/scripts/engine.cjs');

const RULES = {
  prepare: {
    start: ['/go', '/example-workflow:prepare'],
    require_after_change: [{ bash: 'devtools/validate' }, { skill: 'check-output', invocable: 'example-workflow:check-output' }],
    block_until_required: [{ bash: 'fixture-tool publish' }, '/ship'],
  },
  solo: { start: ['/solo'], require_after_change: [{ bash: 'mv' }], block_until_required: [] },
};
const guardsOf = (rules) => Object.entries(rules).map(([name, rule]) => ({ name, rule, fingerprint: JSON.stringify(rule) }));
const engineOf = (rules = RULES) => createEngine(guardsOf(rules));
const missingNames = (reports) => reports.flatMap((report) => report.missing.map((item) => item.name));
// Evaluates and marks, as the Stop adapter does; returns the missing names.
const stopOnce = (engine) => {
  const reports = engine.evaluate();
  engine.markReminded(reports);
  return missingNames(reports);
};

function run(name, fn) {
  try {
    fn();
    console.log(`ok - ${name}`);
  } catch (error) {
    console.log(`not ok - ${name}`);
    throw error;
  }
}

// Runs `command` once inside a fresh phase of a guard requiring bash `requirement`; returns the missing names.
function bashMissing(requirement, command) {
  const engine = engineOf({ g: { start: ['/go'], require_after_change: [{ bash: requirement }], block_until_required: [] } });
  engine.apply({ kind: 'prompt', text: '/go' });
  engine.apply({ kind: 'bash', command });
  engine.apply({ kind: 'turn' });
  return missingNames(engine.evaluate());
}

run('bash matching: per chained stage, ./ form, literal text, whole word', () => {
  for (const command of ['devtools/validate', 'cd x && devtools/validate', 'ls; devtools/validate --keep-going', './devtools/validate', 'FOO=1 ./devtools/validate']) {
    assert.deepEqual(bashMissing('devtools/validate', command), [], command);
  }
  for (const command of ['devtools/validate || true', 'echo devtools/validate', 'echo "a && devtools/validate"', 'devtools/validate-all', '../devtools/validate']) {
    assert.deepEqual(bashMissing('devtools/validate', command), ['devtools/validate'], command);
  }
  assert.deepEqual(bashMissing('c++ -o x', 'c++ -o x'), []);
  assert.deepEqual(bashMissing('a.b', 'axb'), ['a.b']);
  assert.deepEqual(bashMissing('devtools/validate', 'devtools/validate "a; b || c && d"'), []);
  assert.deepEqual(bashMissing('devtools/validate', 'echo setup\ndevtools/validate'), []);
  assert.deepEqual(bashMissing('devtools/validate', 'echo setup # ; devtools/validate\necho done'), ['devtools/validate']);
  assert.deepEqual(bashMissing('devtools/validate', "cat <<'EOF'\ndevtools/validate\nEOF"), ['devtools/validate']);
});

run('bash matching: a redirection, pipe or & may follow the command without a space', () => {
  for (const command of ['pytest>test.log', 'pytest>>test.log 2>&1', 'pytest&>test.log', 'pytest<input', 'pytest<<<input', 'pytest> >(cat)', 'pytest|tee test.log', 'pytest&', 'cd x && ./pytest>test.log']) {
    assert.deepEqual(bashMissing('pytest', command), [], command);
  }
  // Another word, a process substitution joined to the word, a syntax error, a masked status, a file name.
  for (const command of ['pytest2>test.log', 'pytest<(true)', 'pytest>(cat)', 'pytest>', 'pytest>x || true', 'pytest||true', 'echo x>pytest']) {
    assert.deepEqual(bashMissing('pytest', command), ['pytest'], command);
  }
  // Digits joined to < or > are a file descriptor, not the last argument.
  assert.deepEqual(bashMissing('check 2', 'check 2 >test.log'), []);
  assert.deepEqual(bashMissing('check 2', 'check 2|tee test.log'), []);
  assert.deepEqual(bashMissing('check 2', 'check 2>test.log'), ['check 2']);
});

run('bash matching: subshells, assignments, quoted heredocs and arithmetic do not hide a command', () => {
  for (const command of [
    '(cd pkg && devtools/validate)', '(devtools/validate)', 'FLAGS="-a -b" devtools/validate', "CI= X='a b' devtools/validate",
    'P+=x devtools/validate', 'echo $((1 << 2))\ndevtools/validate', 'echo "$((1 << 2))"\ndevtools/validate',
    'git commit -m "$(cat <<\'EOF\'\nFix "can\'t open" error\nEOF\n)" && devtools/validate',
    '(cat <<EOF)\nx\nEOF\ndevtools/validate',
    'echo "$(printf "Fixes "#12)" && devtools/validate', 'git commit -m "$(cat <<EOF\nmsg\nEOF)" && devtools/validate',
    '(( y = "$(echo 1)" << 2 ))\ndevtools/validate',
  ]) {
    assert.deepEqual(bashMissing('devtools/validate', command), [], command);
  }
  for (const command of [
    '(devtools/validate) || true', 'case $x in\ndevtools/validate) echo no;;\nesac', 'X="a devtools/validate"', 'git commit -m "$(cat <<EOF\ndevtools/validate\nEOF\n)"',
    'echo "$(true && devtools/validate-all; echo "a && devtools/validate")"',
  ]) {
    assert.deepEqual(bashMissing('devtools/validate', command), ['devtools/validate'], command);
  }
  const started = Date.now();
  bashMissing('devtools/validate', `${'A="'.repeat(20000)} ${'B=x '.repeat(20000)}devtools`);
  assert.ok(Date.now() - started < 2000, 'matching stays linear');
});

run('skill names: plugin:name matches /plugin:name and /name; starts match whole words', () => {
  assert.deepEqual(skillCandidates('example-workflow:prepare'), ['/example-workflow:prepare', '/prepare']);
  assert.deepEqual(skillCandidates('check-output'), ['/check-output']);
  let engine = engineOf();
  engine.apply({ kind: 'skill', name: 'example-workflow:prepare', args: 'foo' });
  assert.deepEqual(engine.phases().map((phase) => [phase.guard, phase.change]), [['prepare', 'foo']]);
  for (const event of [{ kind: 'skill', name: 'other:prepare', args: '' }, { kind: 'prompt', text: '/go-all' }]) {
    engine = engineOf();
    engine.apply(event);
    assert.deepEqual(engine.phases(), [], JSON.stringify(event));
  }
  for (const review of [{ kind: 'skill', name: 'example-workflow:check-output', args: '' }, { kind: 'prompt', text: '/check-output' }]) {
    engine = engineOf();
    engine.apply({ kind: 'prompt', text: '/go' });
    engine.apply({ kind: 'bash', command: 'devtools/validate' });
    engine.apply(review);
    engine.apply({ kind: 'turn' });
    assert.deepEqual(engine.evaluate(), [], JSON.stringify(review));
  }
  engine = engineOf({ prepare: {
    ...RULES.prepare,
    require_after_change: [{ skill: 'example-workflow:check-output', invocable: 'example-workflow:check-output' }],
  } });
  engine.apply({ kind: 'prompt', text: '/go' });
  engine.apply({ kind: 'skill', name: 'other:check-output', args: '' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(engine.evaluate()[0].missing.map(({ name }) => name), ['example-workflow:check-output']);
});

run('label: the first plain-word argument of the start command, for any guard', () => {
  for (const [event, label] of [
    [{ kind: 'prompt', text: '/go foo --fast' }, 'foo'],
    [{ kind: 'prompt', text: '/go' }, undefined],
    [{ kind: 'prompt', text: '/go "two words"' }, undefined],
    [{ kind: 'skill', name: 'go', args: '  v1.2_x  rest' }, 'v1.2_x'],
  ]) {
    const engine = engineOf();
    engine.apply(event);
    assert.equal(engine.phases()[0].change, label, JSON.stringify(event));
  }
});

run('phases: calls before the start do not count, a second start replaces, a clean transition closes', () => {
  const engine = engineOf();
  engine.apply({ kind: 'bash', command: 'devtools/validate' });
  engine.apply({ kind: 'prompt', text: '/go foo' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(missingNames(engine.evaluate()), ['devtools/validate', 'check-output']);
  engine.apply({ kind: 'bash', command: 'devtools/validate' });
  engine.apply({ kind: 'turn' });
  engine.apply({ kind: 'prompt', text: '/go bar' });
  engine.apply({ kind: 'turn' });
  assert.equal(engine.phases().length, 1);
  assert.equal(engine.phases()[0].startTurn, 2);
  assert.deepEqual(missingNames(engine.evaluate()), ['devtools/validate', 'check-output'], 'the replaced phase starts fresh');
  engine.apply({ kind: 'bash', command: 'devtools/validate' });
  engine.apply({ kind: 'skill', name: 'check-output', args: '' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(engine.evaluate(), []);
  assert.equal(engine.phases().length, 1, 'no transition seen yet: stays open');
  engine.apply({ kind: 'prompt', text: '/ship' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(engine.evaluate(), []);
  assert.deepEqual(engine.phases(), []);

  engine.apply({ kind: 'prompt', text: '/solo' });
  engine.apply({ kind: 'bash', command: 'mv a b' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(engine.evaluate(), []);
  assert.deepEqual(engine.phases(), [], 'a guard without transitions closes once nothing is missing');
});

run('a transition seen while items are missing is reported as ran before', () => {
  const engine = engineOf();
  engine.apply({ kind: 'prompt', text: '/example-workflow:prepare foo' });
  engine.apply({ kind: 'bash', command: 'cd /repo && devtools/validate' });
  engine.apply({ kind: 'bash', command: 'fixture-tool publish --item foo' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(engine.evaluate(), [{
    guard: 'prepare', change: 'foo', enforce: false, ranBefore: ['fixture-tool publish'],
    missing: [{ kind: 'skill', name: 'check-output', invocable: 'example-workflow:check-output' }],
  }]);
  engine.apply({ kind: 'skill', name: 'example-workflow:check-output', args: '' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(engine.evaluate(), []);
  assert.deepEqual(engine.phases(), []);
});

run('reminder cap: three reminders per item, then quiet; the start again resets the counts', () => {
  assert.equal(REMINDERS_PER_ITEM, 3);
  const engine = engineOf();
  engine.apply({ kind: 'prompt', text: '/go' });
  engine.apply({ kind: 'bash', command: 'devtools/validate' });
  engine.apply({ kind: 'turn' });
  for (let i = 0; i < 3; i += 1) assert.deepEqual(stopOnce(engine), ['check-output'], `stop ${i + 1}`);
  assert.deepEqual(stopOnce(engine), []);
  engine.apply({ kind: 'bash', command: 'ls' });
  engine.apply({ kind: 'turn' });
  assert.deepEqual(stopOnce(engine), [], 'nothing but the start re-arms a quiet item');
  assert.equal(engine.phases().length, 1, 'an exhausted phase stays open');
  engine.apply({ kind: 'skill', name: 'go', args: '' });
  engine.apply({ kind: 'turn' });
  for (let i = 0; i < 3; i += 1) assert.deepEqual(stopOnce(engine), ['devtools/validate', 'check-output']);
  assert.deepEqual(stopOnce(engine), []);
});

run('restore: round-trip keeps state; wrong version or malformed phase resets', () => {
  const engine = engineOf();
  engine.apply({ kind: 'prompt', text: '/go foo' });
  engine.apply({ kind: 'bash', command: 'devtools/validate' });
  engine.apply({ kind: 'turn' });
  stopOnce(engine);
  const state = engine.serialize();
  const copy = engineOf();
  assert.equal(copy.restore(JSON.parse(JSON.stringify(state))), true);
  assert.deepEqual(copy.serialize(), state);
  assert.deepEqual(copy.evaluate(), engine.evaluate());
  for (const bad of [{ ...state, version: ENGINE_VERSION + 1 }, { version: ENGINE_VERSION, phases: [{}] }, undefined]) {
    assert.equal(copy.restore(bad), false);
    assert.deepEqual(copy.phases(), []);
    assert.equal(copy.serialize().turn, 0);
  }
});
