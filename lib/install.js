'use strict'

const { spawnSync } = require('child_process')
const path = require('path')
const fs = require('fs')
const { isWindows, installDir } = require('./platform')
const { bootstrap } = require('./bootstrap')
const { preinstallCleanup } = require('./uninstall')
const { checkPrerequisites } = require('./prerequisites')
const { assertClean } = require('./clean-clone')
const { retireLegacyJob } = require('./legacy-token-job')

async function run(args = []) {
  await checkPrerequisites()
  if (fs.existsSync(path.join(installDir, '.git'))) assertClean(installDir)
  preinstallCleanup()
  bootstrap()
  if (isWindows) {
    require('./adapters/windows').installGlobalWindows(installDir)
  } else {
    const env = { ...process.env, PRISM_PREINSTALL_CLEANUP_DONE: '1' }
    const result = spawnSync('bash', [path.join(installDir, 'install.sh')], { stdio: 'inherit', env })
    if (result.status !== 0) process.exit(result.status ?? 1)
  }
  retireLegacyJob()
  if (args.includes('--dashboard')) require('./ledger').runTokens()
}

module.exports = { run }
