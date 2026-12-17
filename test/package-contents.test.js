'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const path = require('node:path')

const REPO = path.resolve(__dirname, '..')

test('npm package excludes caches and test-only Python files', () => {
  const result = spawnSync('npm', ['pack', '--dry-run', '--json'], { cwd: REPO, encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr)
  // npm 10 prints an array of packages; npm 11+ an object keyed by package name.
  // Lifecycle scripts may print first, so parse from the first top-level bracket.
  const start = result.stdout.search(/^[[{]/m)
  assert.ok(start >= 0, result.stdout)
  const parsed = JSON.parse(result.stdout.slice(start))
  const pkg = Array.isArray(parsed) ? parsed[0] : Object.values(parsed)[0]
  const files = pkg.files.map(row => row.path)
  assert.equal(files.some(file => file.includes('__pycache__') || file.endsWith('.pyc')), false)
  assert.equal(files.some(file => /^scripts\/test_.*\.py$/.test(file)), false)
  assert.ok(files.includes('scripts/token_report.py'))
  assert.ok(files.includes('scripts/adapters/registry.py'))
})
