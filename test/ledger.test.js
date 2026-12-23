'use strict'

// `100xprism tokens|dashboard|value` pass the work to prism-ledger.

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { findLedger, tokensCommand } = require('../lib/ledger')

const CLI = path.resolve(__dirname, '..', 'bin', '100xprism.js')
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), '100x-ledger-'))

function fakeLedger(dir, script = 'echo "$@"') {
  fs.mkdirSync(dir, { recursive: true })
  const file = path.join(dir, 'prism-ledger')
  fs.writeFileSync(file, `#!/bin/sh\n${script}\n`, { mode: 0o755 })
  return file
}

function cli(args, { home = tmp(), bin } = {}) {
  const PATH = [bin, path.dirname(process.execPath), '/usr/bin', '/bin'].filter(Boolean)
    .filter(dir => dir === bin || !fs.existsSync(path.join(dir, 'prism-ledger'))).join(path.delimiter)
  return spawnSync(process.execPath, [CLI, ...args], { encoding: 'utf8', env: { ...process.env, HOME: home, PATH } })
}

test('old flags reach the prism-ledger command that does the job now', () => {
  assert.deepEqual(tokensCommand([]), ['dashboard', '--open'])
  assert.deepEqual(tokensCommand(['--no-open']), ['dashboard'])
  assert.deepEqual(tokensCommand(['--json', '--tool', 'codex']), ['tokens', '--json', '--tool', 'codex'])
  assert.deepEqual(tokensCommand(['--print']), ['tokens'])
  assert.deepEqual(tokensCommand(['--verify-history']), ['scan', '--verify-history'])
})

test('commands pass their arguments, output and exit code through', { skip: process.platform === 'win32' }, () => {
  const bin = tmp()
  fakeLedger(bin, 'echo "$@"; exit 3')
  for (const [args, expected] of [[['tokens'], 'dashboard --open'], [['dashboard', '--no-open'], 'dashboard'],
    [['value', 'dir', '--json'], 'value dir --json']]) {
    const result = cli(args, { bin })
    assert.equal(result.stdout.trim(), expected)
    assert.equal(result.status, 3)
  }
})

test('finds a uv or pipx install that is not on PATH', { skip: process.platform === 'win32' }, () => {
  const home = tmp()
  const file = fakeLedger(path.join(home, '.local', 'bin'))
  assert.equal(findLedger({ PATH: '/nowhere' }, home), file)
})

test('says how to install or update prism-ledger', { skip: process.platform === 'win32' }, () => {
  const missing = cli(['tokens'])
  assert.equal(missing.status, 1)
  assert.match(missing.stderr, /uv tool install prism-ledger/)
  const bin = tmp()
  fakeLedger(bin, 'exit 2')
  assert.match(cli(['value'], { bin }).stderr, /uv tool install --upgrade prism-ledger/)
})
