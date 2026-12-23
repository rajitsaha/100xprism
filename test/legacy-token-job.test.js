'use strict'

// Moving off the 3.5-3.6 token collector: the old job goes, its history stays, and nothing is
// deleted without proof that 100xprism made it.

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { createLegacyJob, retireLegacyJob, MARKER, LABEL } = require('../lib/legacy-token-job')

const REPO = path.resolve(__dirname, '..')

// What a 3.6 install leaves behind, with launchctl and ps faked.
function installed(options = {}) {
  const home = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), '100x-legacy-')))
  const root = path.join(home, '.100xprism', 'token-economics')
  const generation = path.join(root, 'generation-1')
  const db = path.join(generation, 'token-economics.sqlite3')
  const artifacts = []
  const add = (file, kind, content) => {
    if (kind === 'generation' || kind === 'directory') fs.mkdirSync(file, { recursive: true })
    else if (kind === 'symlink') fs.symlinkSync(content, file)
    else fs.writeFileSync(file, content)
    artifacts.push({ path: file, kind })
  }
  add(generation, 'generation')
  add(path.join(generation, '.100xprism-generated'), 'file', MARKER + '\n')
  add(db, 'database', 'SQLite format 3\0 history')
  add(path.join(generation, 'scripts'), 'directory')
  add(path.join(generation, 'scripts', 'token-dashboard.py'), 'file', '')
  add(path.join(root, 'current'), 'symlink', 'generation-1')
  add(path.join(root, 'launcher.py'), 'file', '')
  add(path.join(root, 'manifest.lock'), 'file', '')
  add(path.join(root, 'collector.lock'), 'file', '')
  const manifest = path.join(home, '.100xprism', 'token-economics-manifest.json')
  const saveManifest = (extra = []) => fs.writeFileSync(manifest,
    JSON.stringify({ schema: 1, marker: MARKER, root, artifacts: [...artifacts, ...extra] }))
  saveManifest()
  const agent = path.join(home, 'Library', 'LaunchAgents', `${LABEL}.plist`)
  fs.mkdirSync(path.dirname(agent), { recursive: true })
  fs.writeFileSync(agent, `<!-- ${MARKER} --><string>${LABEL}</string><string>${path.join(root, 'launcher.py')}</string>`)

  const calls = []
  const killed = []
  const run = (command, args, opts) => {
    calls.push([command, ...args])
    if (command === 'launchctl') return { status: args[0] === 'print' ? (options.stillLoaded ? 0 : 1) : (options.bootout ?? 0) }
    if (command === 'ps') return { status: 0, stdout: options.ps || '' }
    return spawnSync(command, args, opts)
  }
  const settings = { home, run, kill: pid => killed.push(pid) }
  return { home, root, generation, db, manifest, agent, calls, killed, saveManifest, settings, job: createLegacyJob(settings) }
}

const quietly = fn => {
  const { log, warn } = console
  const lines = []
  console.log = console.warn = line => lines.push(line)
  try { return [fn(), lines.join('\n')] } finally { Object.assign(console, { log, warn }) }
}

test('update removes the old job, keeps its history and says what to install', () => {
  const old = installed()
  const saved = process.env.PATH
  process.env.PATH = '/usr/bin:/bin'
  try {
    const [removed, said] = quietly(() => retireLegacyJob(old.settings))
    assert.equal(removed, true)
    assert.match(said, /history was kept/)
    assert.match(said, /uv tool install prism-ledger/)
  } finally { process.env.PATH = saved }
  assert.equal(fs.existsSync(old.agent), false)
  assert.ok(old.calls.some(c => c[0] === 'launchctl' && c[1] === 'bootout'))
  assert.ok(fs.existsSync(path.join(old.root, 'current', 'token-economics.sqlite3')))
  assert.deepEqual(quietly(() => retireLegacyJob(old.settings)), [false, ''], 'nothing left to do or say')
})

// `~/100xprism/update.sh` of 3.5-3.6 calls this from the new version after it pulls.
test('an update that runs the old update.sh directly removes the job too', () => {
  const old = installed()
  const bin = path.join(old.home, 'bin')
  const calls = path.join(old.home, 'launchctl.log')
  fs.mkdirSync(bin)
  fs.writeFileSync(path.join(bin, 'launchctl'), `#!/bin/sh\necho "$@" >> "${calls}"\n`, { mode: 0o755 })
  const env = { ...process.env, HOME: old.home, PATH: `${bin}:/usr/bin:/bin` } // never the real launchctl
  const run = spawnSync(process.execPath, [path.join(REPO, 'lib', 'uninstall.js'), '--hooks-only'], { env, encoding: 'utf8' })
  assert.equal(run.status, 0, run.stderr)
  assert.match(run.stdout, /old 100xprism background job was removed/)
  assert.match(fs.readFileSync(calls, 'utf8'), /^bootout /)
  assert.equal(fs.existsSync(old.agent), false)
  assert.ok(fs.existsSync(old.db), 'history kept')
})

test('a LaunchAgent 100xprism did not write is left alone', () => {
  const old = installed()
  fs.writeFileSync(old.agent, `<string>${LABEL}</string>`)
  assert.equal(old.job.retire(), false)
  assert.ok(fs.existsSync(old.agent))
  assert.equal(old.calls.length, 0)
})

test('a job that will not stop keeps its file, and never fails the update', () => {
  const old = installed({ bootout: 5, stillLoaded: true })
  const [removed, said] = quietly(() => retireLegacyJob(old.settings))
  assert.equal(removed, false)
  assert.match(said, /Could not stop/)
  assert.ok(fs.existsSync(old.agent))
  assert.equal(installed({ bootout: 5 }).job.retire(), true, 'already unloaded is fine')
})

test('stops only a process that is running an old token dashboard of ours', () => {
  const record = (old, script) => fs.writeFileSync(path.join(old.home, '.100xprism', 'token-dashboard.pid'), JSON.stringify({ pid: 4242, script }))
  const ours = '/scripts/token-dashboard.py'
  let old = installed()
  const script = path.join(old.generation, ours)
  record(old, script)
  assert.equal(old.job.stopDashboard(), null, 'the pid now belongs to something else')

  const running = { ...old.settings, run: () => ({ status: 0, stdout: `python3 ${script}` }) }
  assert.equal(createLegacyJob(running).stopDashboard(), 4242)
  assert.deepEqual(old.killed, [4242])

  old = installed({ ps: 'python3 /elsewhere/token-dashboard.py' })
  record(old, '/elsewhere/token-dashboard.py')
  assert.equal(old.job.stopDashboard(), null)
})

test('purge deletes exactly what the manifest lists', () => {
  const old = installed()
  old.job.purge()
  for (const gone of [old.root, old.manifest, old.agent]) assert.equal(fs.existsSync(gone), false, gone)
})

test('purge refuses anything it cannot prove it owns', () => {
  const refuses = (change, message) => {
    const old = installed()
    change(old)
    assert.throws(() => old.job.purge(), message)
    assert.ok(fs.existsSync(old.db) || fs.lstatSync(old.db), 'history kept')
    assert.ok(fs.existsSync(old.manifest), 'manifest kept')
  }
  refuses(old => old.saveManifest([{ path: path.join(old.home, 'mine.txt'), kind: 'file' }]), /outside/)
  refuses(old => old.saveManifest([{ path: path.join(old.root, '..', '..', 'mine.txt'), kind: 'file' }]), /outside/)
  refuses(old => old.saveManifest([{ path: old.db, kind: 'folder' }]), /kind/)
  refuses(old => {
    fs.symlinkSync(old.home, path.join(old.root, 'escape'))
    old.saveManifest([{ path: path.join(old.root, 'escape', 'mine.txt'), kind: 'file' }])
  }, /symlink/)
  refuses(old => fs.writeFileSync(old.db, 'not a database, sorry'), /SQLite header/)
  refuses(old => fs.writeFileSync(path.join(old.generation, '.100xprism-generated'), 'someone else'), /marker/)
})

test('purge keeps files that were added to its folder', () => {
  const old = installed()
  const foreign = path.join(old.generation, 'notes.txt')
  fs.writeFileSync(foreign, 'mine')
  assert.throws(() => old.job.purge(), /not empty/)
  assert.equal(fs.readFileSync(foreign, 'utf8'), 'mine')
})

// The 3.6 updater runs this file from the new version, with these flags, before it pulls.
test('the collector stub carries the history over and otherwise does nothing', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), '100x-stub-'))
  const [from, to] = [path.join(dir, 'old.sqlite3'), path.join(dir, 'new.sqlite3')]
  const python = (...args) => spawnSync('python3', ['-B', ...args], { encoding: 'utf8' })
  python('-c', `import sqlite3; c = sqlite3.connect(${JSON.stringify(from)}); c.execute("create table t (v)"); c.execute("insert into t values (7)"); c.commit()`)
  const stub = path.join(REPO, 'scripts', 'token-collector.py')
  const staged = python(stub, '--db', to, '--root', dir, '--lock-held', '--backup-from', from)
  assert.equal(staged.status, 0, staged.stderr)
  assert.equal(python('-c', `import sqlite3; print(sqlite3.connect(${JSON.stringify(to)}).execute("select v from t").fetchone()[0])`).stdout.trim(), '7')
  for (const flags of [['--lock-held', '--validate'], []]) {
    assert.equal(python(stub, '--db', to, '--root', dir, ...flags).status, 0)
  }
})
