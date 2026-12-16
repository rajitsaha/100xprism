'use strict'

const test = require('node:test')
const assert = require('node:assert')
const fs = require('fs')
const os = require('os')
const path = require('path')
const { execFileSync } = require('child_process')
const { stashIfDirty } = require('../lib/bootstrap')

function repo() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'autostash-'))
  const git = (...a) => execFileSync('git', ['-C', dir, ...a], { encoding: 'utf8' })
  git('init', '-q')
  git('config', 'user.email', 't@example.com')
  git('config', 'user.name', 't')
  fs.writeFileSync(path.join(dir, 'a.txt'), 'one\n')
  git('add', '.')
  git('-c', 'commit.gpgsign=false', 'commit', '-qm', 'init')
  return { dir, git }
}

test('a clean clone is left alone', () => {
  const { dir, git } = repo()
  assert.strictEqual(stashIfDirty(dir), null)
  assert.strictEqual(git('stash', 'list'), '')
})

test('tracked and untracked edits are stashed, not lost', () => {
  const { dir, git } = repo()
  fs.writeFileSync(path.join(dir, 'a.txt'), 'edited\n')
  fs.writeFileSync(path.join(dir, 'new.txt'), 'new\n')
  const message = stashIfDirty(dir, new Date('2026-01-02T03:04:05Z'))
  assert.match(message, /100xprism auto-stash before update 2026-01-02T03:04:05/)
  assert.strictEqual(git('status', '--porcelain'), '')
  assert.match(git('stash', 'list'), /100xprism auto-stash/)
  git('stash', 'pop', '-q')
  assert.strictEqual(fs.readFileSync(path.join(dir, 'a.txt'), 'utf8'), 'edited\n')
  assert.ok(fs.existsSync(path.join(dir, 'new.txt')))
})
