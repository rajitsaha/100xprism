'use strict'

// Checks the tools 100xprism needs before install runs, and offers to install
// the missing ones on macOS via Homebrew. Missing prerequisites are reported,
// never fatal: install continues and the affected step explains what is skipped.

const { spawnSync } = require('child_process')
const readline = require('readline')
const { isMac } = require('./platform')

const MIN_NODE = [18, 0]
const MIN_PYTHON = [3, 10] // conservative; the token collector failed on Apple's 3.9

function probe(command, args, options = {}) {
  const result = spawnSync(command, args, { encoding: 'utf8', ...options })
  if (result.error || result.status !== 0) return null
  return (result.stdout || '').trim()
}

function parseVersion(text) {
  const match = /(\d+)\.(\d+)/.exec(text || '')
  return match ? [Number(match[1]), Number(match[2])] : null
}

function atLeast(version, minimum) {
  if (!version) return false
  if (version[0] !== minimum[0]) return version[0] > minimum[0]
  return version[1] >= minimum[1]
}

// Each check reports whether it passed, the version found, and how to install it.
const CHECKS = [
  {
    name: 'node',
    label: `Node.js >= ${MIN_NODE.join('.')}`,
    brew: ['node'],
    check: (run) => {
      const version = parseVersion(process.versions.node)
      return { ok: atLeast(version, MIN_NODE), found: process.versions.node }
    },
  },
  {
    name: 'npm',
    label: 'npm',
    brew: ['node'], // npm ships with Node
    check: (run, platform) => {
      // On Windows npm is an npm.cmd shim, which only a shell can launch.
      const out = run('npm', ['--version'], { shell: platform === 'win32' })
      return { ok: Boolean(out), found: out }
    },
  },
  {
    name: 'git',
    label: 'git',
    brew: ['git'],
    check: (run) => {
      const out = run('git', ['--version'])
      return { ok: Boolean(out), found: out }
    },
  },
  {
    name: 'bun',
    label: 'Bun (required by the claude-mem plugin)',
    brew: ['oven-sh/bun/bun'],
    check: (run) => {
      const out = run('bun', ['--version'])
      return { ok: Boolean(out), found: out }
    },
  },
  {
    name: 'python3',
    label: `Python >= ${MIN_PYTHON.join('.')} (token-usage collection)`,
    brew: ['python'],
    check: (run) => {
      const out = run('python3', ['-c', 'import sys; print("%d.%d" % sys.version_info[:2])'])
      return { ok: atLeast(parseVersion(out), MIN_PYTHON), found: out }
    },
  },
]

function brewAvailable(run) {
  return Boolean(run('brew', ['--version']))
}

function manualHint(check) {
  return `  - ${check.label}: install it manually, then rerun the installer.`
}

// Returns { missing: [...], ok: [...] } without printing or prompting.
function inspect({ run = probe, platform = process.platform } = {}) {
  const ok = []
  const missing = []
  for (const check of CHECKS) {
    const result = check.check(run, platform)
    ;(result.ok ? ok : missing).push({ ...check, found: result.found })
  }
  return { ok, missing }
}

// Resolves with the typed answer. If input closes first (Ctrl-D, EOF) it resolves
// to '' so the caller takes the default "no" instead of leaving the promise pending.
function ask(question, { input = process.stdin, output = process.stdout } = {}) {
  return new Promise((resolve) => {
    const rl = readline.createInterface({ input, output })
    rl.on('close', () => resolve(''))
    // Resolve before closing: close() emits 'close' synchronously, and that must not win.
    rl.question(question, (answer) => { resolve(answer.trim()); rl.close() })
  })
}

// Runs the check, reports results, and offers to install what is missing.
// Resolves to the inspection result. Never throws for a missing prerequisite.
async function checkPrerequisites({ run = probe, interactive = Boolean(process.stdin.isTTY) && !process.env.CI, prompt = ask, log = console.log } = {}) {
  const result = inspect({ run })
  if (result.missing.length === 0) {
    log('Prerequisites ✓ ' + result.ok.map((c) => c.name).join(', '))
    return result
  }

  log('Missing prerequisites:')
  for (const check of result.missing) log(`  - ${check.label}`)

  const canBrew = isMac && brewAvailable(run)
  if (!canBrew) {
    log('Install these first, then rerun the installer:')
    for (const check of result.missing) log(manualHint(check))
    return result
  }

  const formulas = [...new Set(result.missing.flatMap((c) => c.brew))]
  const command = ['brew', 'install', ...formulas].join(' ')
  if (!interactive) {
    log(`Install them with: ${command}`)
    return result
  }

  const answer = await prompt(`Install the missing prerequisites now with \`${command}\`? [y/N]: `)
  if (!/^y(es)?$/i.test(answer)) {
    log(`Skipped. Install later with: ${command}`)
    return result
  }

  const install = spawnSync('brew', ['install', ...formulas], { stdio: 'inherit' })
  if (install.status !== 0) log('Homebrew install did not finish. Continuing; affected steps will explain what is skipped.')
  return inspect({ run })
}

module.exports = { CHECKS, inspect, ask, checkPrerequisites, parseVersion, atLeast, MIN_NODE, MIN_PYTHON }
