'use strict'

// The gate hook and its recorder: what counts as a commit or push, which repository it is judged
// against, and what a recorded pass covers.

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const HOOKS = path.resolve(__dirname, '..', 'hooks')
const tmp = name => fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), `100x-${name}-`)))

function setup() {
  const env = { ...process.env, HOME: tmp('home') }
  const git = (repo, ...args) => spawnSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@t.co', '-c', 'commit.gpgsign=false', '-C', repo, ...args], { encoding: 'utf8' })
  const newRepo = () => {
    const repo = tmp('gate')
    git(repo, 'init', '-q')
    fs.writeFileSync(path.join(repo, 'a.txt'), 'hello\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'init')
    return repo
  }
  const gatePass = (repo, ...args) => spawnSync('python3', [path.join(HOOKS, 'gate-pass.py'), '--repo', repo, ...args], { env, encoding: 'utf8' })
  const hook = (cwd, command) => spawnSync('python3', [path.join(HOOKS, 'pretooluse-gate.py')], {
    env, encoding: 'utf8', input: JSON.stringify({ tool_name: 'Bash', cwd, tool_input: { command } }),
  }).status
  return { git, newRepo, gatePass, hook }
}

test('finds the git commands a line would run, not the words in it', () => {
  const cases = [
    ['git commit -m "x"', 'commit@/w'],
    ['cd sub && git push origin main', 'push@/w/sub'],
    ['git -C /a/b commit -m x', 'commit@/a/b'],
    ['git -c user.name=x --no-pager push', 'push@/w'],
    ['/usr/bin/git push 2>&1 | tail -3', 'push@/w'],
    ['FOO=1 sudo git push', 'push@/w'],
    ['R=/r; cd "$R/x"\ngit commit -am y', 'commit@/r/x'],
    ['cd "$UNKNOWN_DIR" && git push', 'push@/w'],
    ['(cd /q; git commit)', 'commit@/q'],
    ['if git commit -m x; then echo; fi', 'commit@/w'],
    ['for i in 1; do git commit -m x; done', 'commit@/w'],
    ['bash -lc "cd /z && git push"', 'push@/z'],
    ['bash <<EOF\ngit commit -m x\nEOF', 'commit@/w'],
    ['eval "git push"', 'push@/w'],
    ['x="$(git push)"', 'push@/w'],
    ['git add -A && git commit -m "$(cat <<\'EOF\'\nfix: git push thing\n\nit\'s ok (really)\nEOF\n)" && git push', 'add@/w commit@/w push@/w'],
    ['git commit \\\n  -m x', 'commit@/w'],
    ['git stash push', 'stash@/w'],
    ['git log --grep=commit | head', 'log@/w'],
    ['git config push.default simple', 'config@/w'],
    ['echo "git commit"', ''],
    ['grep -rn "git push" .', ''],
    ["cat > t.py <<'E'\ngit commit\nE\nls", ''],
    ['python3 x.py # git commit', ''],
  ]
  const run = spawnSync('python3', ['-B', '-c', `
import json, sys
sys.path.insert(0, ${JSON.stringify(path.join(HOOKS, 'lib'))})
from hooklib import git_calls
print(json.dumps([" ".join("@".join(c) for c in git_calls(cmd, "/w")) for cmd in json.load(sys.stdin)]))`],
  { input: JSON.stringify(cases.map(c => c[0])), encoding: 'utf8' })
  assert.equal(run.status, 0, run.stderr)
  const got = JSON.parse(run.stdout)
  assert.deepEqual(cases.map((c, i) => [c[0], got[i]]), cases)
})

test('a pass is recorded only when every check ran, passed and left the files alone', () => {
  const { newRepo, gatePass, hook } = setup()
  const repo = newRepo()
  assert.notEqual(gatePass(repo).status, 0, 'no checks named')
  assert.notEqual(gatePass(repo, '--', 'true', 'false').status, 0, 'a check failed')
  assert.match(gatePass(repo, '--', 'echo x > new.txt').stderr, /changed files/)
  assert.equal(hook(repo, 'git commit -m x'), 2)
  assert.notEqual(gatePass(repo, '--check').status, 0)
  assert.equal(gatePass(repo, '--', 'test -f a.txt').status, 0)
  assert.equal(gatePass(repo, '--check').status, 0)
  assert.equal(hook(repo, 'git commit -m x'), 0)
})

test('a pass survives staging and committing, and covers the push', () => {
  const { git, newRepo, gatePass, hook } = setup()
  const repo = newRepo()
  fs.writeFileSync(path.join(repo, 'new.txt'), 'one\n')
  gatePass(repo, '--', 'true')
  const before = git(repo, 'status', '--porcelain').stdout
  assert.equal(before, '?? new.txt\n', 'recording must not stage anything')
  git(repo, 'add', '-A')
  assert.equal(hook(repo, 'git commit -m x'), 0)
  assert.equal(hook(repo, 'git push'), 2, 'HEAD does not hold the checked files yet')
  assert.equal(hook(repo, 'git commit -m x && git push'), 0)
  git(repo, 'commit', '-qm', 'x')
  assert.equal(hook(repo, 'git push'), 0)
})

test('editing an untracked file after the pass needs a new one', () => {
  const { newRepo, gatePass, hook } = setup()
  const repo = newRepo()
  fs.writeFileSync(path.join(repo, 'new.txt'), 'one\n')
  gatePass(repo, '--', 'true')
  fs.writeFileSync(path.join(repo, 'new.txt'), 'two\n')
  assert.equal(hook(repo, 'git commit -m x'), 2)
})

test('pushing a commit that left some checked files out is blocked', () => {
  const { git, newRepo, gatePass, hook } = setup()
  const repo = newRepo()
  fs.writeFileSync(path.join(repo, 'a.txt'), 'uses b\n')
  fs.writeFileSync(path.join(repo, 'b.txt'), 'b\n')
  gatePass(repo, '--', 'true')
  git(repo, 'commit', '-qm', 'x', 'a.txt')
  assert.equal(hook(repo, 'git push'), 2)
})

test('the repository the command targets is judged, not the session folder', () => {
  const { git, newRepo, gatePass, hook } = setup()
  const session = newRepo()
  const other = newRepo()
  fs.writeFileSync(path.join(other, 'a.txt'), 'other\n')
  gatePass(session, '--', 'true')
  assert.equal(hook(session, `git -C ${other} commit -am x`), 2)
  assert.equal(hook(session, `cd ${other} && git commit -am x`), 2)
  gatePass(other, '--', 'true')
  assert.equal(hook(session, `cd ${other} && git commit -am x`), 0)
  assert.equal(hook(session, 'git commit -m x'), 0, 'both passes are kept')

  const worktree = path.join(tmp('wt'), 'w')
  git(session, 'worktree', 'add', '-q', worktree)
  fs.writeFileSync(path.join(worktree, 'a.txt'), 'in worktree\n')
  assert.equal(hook(session, `cd ${worktree} && git commit -am x`), 2)
  gatePass(worktree, '--', 'true')
  assert.equal(hook(session, `cd ${worktree} && git commit -am x`), 0)
})

test('a line with unbalanced quotes is still checked', () => {
  const { newRepo, hook } = setup()
  assert.equal(hook(newRepo(), "echo it's; git push"), 2)
})
