'use strict'

const { spawnSync } = require('child_process')
const fs = require('fs')
const path = require('path')
const { installDir } = require('./platform')
const { migrateLegacy } = require('./migrate')

const REPO_URL = 'https://github.com/rajitsaha/100xprism.git'

// Local edits in the stable clone (by hand, or by a tool that wrote into it)
// make `git pull --rebase` refuse, so install and upgrade used to fail. Set
// them aside in a named stash instead: nothing is lost, and the pull proceeds.
// Returns the stash message, or null when the clone was clean.
function stashIfDirty(dir, now = new Date()) {
  const status = spawnSync('git', ['-C', dir, 'status', '--porcelain', '--untracked-files=all'], { encoding: 'utf8' })
  if (status.status !== 0 || !status.stdout.trim()) return null
  const message = `100xprism auto-stash before update ${now.toISOString()}`
  const stash = spawnSync('git', ['-C', dir, 'stash', 'push', '--include-untracked', '-m', message], { encoding: 'utf8' })
  if (stash.status !== 0) {
    console.error('Error: ' + dir + ' has local changes and they could not be stashed:\n' + (stash.stderr || '').trim())
    process.exit(stash.status ?? 1)
  }
  console.log('Local changes in ' + dir + ' were saved to a git stash so the update can proceed.')
  console.log('  See them:     git -C ' + JSON.stringify(dir) + ' stash list')
  console.log('  Restore them: git -C ' + JSON.stringify(dir) + ' stash pop')
  return message
}

function bootstrap(dir = installDir) {
  migrateLegacy()
  const gitDir = path.join(dir, '.git')

  if (fs.existsSync(gitDir)) {
    console.log('100xprism already installed — pulling latest...')
    stashIfDirty(dir)
    const result = spawnSync('git', ['-C', dir, 'pull', '--rebase', 'origin', 'main', '--quiet'], { stdio: 'inherit' })
    if (result.status !== 0) {
      console.error('Error: git pull failed. Check your network or resolve any conflicts in ' + dir)
      process.exit(result.status ?? 1)
    }
  } else {
    console.log('Installing 100xprism...')
    fs.mkdirSync(path.dirname(dir), { recursive: true })
    const result = spawnSync('git', ['clone', REPO_URL, dir, '--quiet'], { stdio: 'inherit' })
    if (result.status !== 0) {
      console.error('Error: git clone failed. Check your network and try again.')
      process.exit(result.status ?? 1)
    }
  }
}

module.exports = { bootstrap, stashIfDirty }
