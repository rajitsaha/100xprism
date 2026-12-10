'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')

const { parseVersion, atLeast, inspect, checkPrerequisites, MIN_PYTHON } = require('../lib/prerequisites')

function fakeRun(table) {
  return (command, args) => {
    const key = [command, ...args].join(' ')
    return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : null
  }
}

const ALL_PRESENT = {
  'npm --version': '11.0.0',
  'git --version': 'git version 2.40.0',
  'bun --version': '1.4.5',
  'python3 -c import sys; print("%d.%d" % sys.version_info[:2])': '3.15',
}

test('parseVersion reads major and minor and rejects junk', () => {
  assert.deepEqual(parseVersion('Python 3.9.6'), [3, 9])
  assert.deepEqual(parseVersion('26.15.0'), [26, 15])
  assert.equal(parseVersion('none'), null)
})

test('atLeast compares major then minor', () => {
  assert.equal(atLeast([3, 10], MIN_PYTHON), true)
  assert.equal(atLeast([3, 9], MIN_PYTHON), false)
  assert.equal(atLeast([4, 0], MIN_PYTHON), true)
  assert.equal(atLeast(null, MIN_PYTHON), false)
})

test('inspect reports nothing missing when every tool is present', () => {
  const result = inspect({ run: fakeRun(ALL_PRESENT) })
  assert.deepEqual(result.missing.map((c) => c.name), [])
})

test('inspect flags an old Apple Python 3.9 as missing', () => {
  const result = inspect({ run: fakeRun({ ...ALL_PRESENT, 'python3 -c import sys; print("%d.%d" % sys.version_info[:2])': '3.9' }) })
  assert.deepEqual(result.missing.map((c) => c.name), ['python3'])
})

test('inspect flags absent Bun and git', () => {
  const table = { ...ALL_PRESENT }
  delete table['bun --version']
  delete table['git --version']
  const result = inspect({ run: fakeRun(table) })
  assert.deepEqual(result.missing.map((c) => c.name).sort(), ['bun', 'git'])
})

test('checkPrerequisites never prompts when non-interactive and does not throw', async () => {
  const logs = []
  let asked = false
  const result = await checkPrerequisites({
    run: fakeRun({}),
    interactive: false,
    prompt: async () => { asked = true; return 'y' },
    log: (line) => logs.push(line),
  })
  assert.equal(asked, false)
  assert.ok(result.missing.length > 0)
  assert.ok(logs.some((line) => line.includes('Install')))
})
