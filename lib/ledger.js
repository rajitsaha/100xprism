'use strict'

// Token spend, the dashboard and delivery reports come from prism-ledger. These commands keep
// their 100xprism names and pass the work on; there is no scanner or price table here.

const { spawnSync } = require('child_process')
const fs = require('fs')
const os = require('os')
const path = require('path')

const SCAN_FLAGS = ['--verify-history', '--enable-content-search', '--disable-content-search']
const INSTALL = [
  '  uv tool install prism-ledger        # or: pipx install prism-ledger',
  '  prism-ledger service install        # scan in the background and serve the dashboard',
].join('\n')

function findLedger(env = process.env, home = os.homedir()) {
  if (process.platform === 'win32') return null // prism-ledger supports macOS and Linux
  // uv and pipx install into ~/.local/bin, which is not always on PATH.
  const dirs = [...(env.PATH || '').split(path.delimiter).filter(Boolean), path.join(home, '.local', 'bin')]
  for (const dir of dirs) {
    const candidate = path.join(dir, 'prism-ledger')
    try {
      fs.accessSync(candidate, fs.constants.X_OK)
      if (fs.statSync(candidate).isFile()) return candidate
    } catch { /* not here */ }
  }
  return null
}

// The prism-ledger command for `100xprism tokens ...`.
function tokensCommand(args = []) {
  if (args.some(a => SCAN_FLAGS.includes(a))) return ['scan', ...args]
  const report = ['--json', '--tool', '--print']
  if (args.some(a => report.includes(a) || a.startsWith('--tool='))) {
    return ['tokens', ...args.filter(a => a !== '--print')]
  }
  return ['dashboard', ...(args.includes('--no-open') ? [] : ['--open']), ...args.filter(a => a !== '--no-open')]
}

function run(command) {
  const binary = findLedger()
  if (!binary) {
    console.error(process.platform === 'win32'
      ? 'Token spend comes from prism-ledger, which supports macOS and Linux only.'
      : `Token spend comes from prism-ledger, which is not installed. Install it with:\n${INSTALL}`)
    process.exitCode = 1
    return
  }
  const result = spawnSync(binary, command, { stdio: 'inherit' })
  if (result.error) console.error(result.error.message)
  process.exitCode = result.status ?? 1
  // argparse exits 2 for a command this prism-ledger does not have yet.
  if (result.status === 2) console.error('If prism-ledger does not know that command, update it: uv tool install --upgrade prism-ledger')
}

module.exports = {
  INSTALL,
  findLedger,
  tokensCommand,
  runTokens: (args = []) => run(tokensCommand(args)),
  runValue: (args = []) => run(['value', ...args]),
}
