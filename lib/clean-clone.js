'use strict'

const { spawnSync } = require('child_process')

// A pull would refuse or overwrite local edits in the stable clone, so say how to keep them first.
function assertClean(clone) {
  const result = spawnSync('git', ['-C', clone, 'status', '--porcelain', '--untracked-files=all'], { encoding: 'utf8' })
  if (result.status !== 0) throw new Error((result.stderr || result.error?.message || 'git status failed').trim())
  if (!result.stdout.trim()) return
  const lines = result.stdout.trimEnd().split('\n')
  const shown = lines.slice(0, 10).map(l => `    ${l}`).concat(lines.length > 10 ? [`    ... and ${lines.length - 10} more`] : [])
  const at = `git -C ${JSON.stringify(clone)}`
  const error = new Error([
    `Refusing update: ${clone} has tracked or untracked changes that a pull would overwrite:`,
    ...shown,
    `Keep them:    ${at} stash -u   (restore later with: stash pop)`,
    `Discard them: ${at} reset --hard && ${at} clean -fd`,
    'Then rerun the command.',
  ].join('\n'))
  error.userFacing = true
  throw error
}

module.exports = { assertClean }
