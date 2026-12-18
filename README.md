<div align="center">

<img src="https://raw.githubusercontent.com/rajitsaha/100xprism/main/assets/100xprism-logo.svg" alt="100xPrism logo" width="110" />

# 100xPrism

**One set of AI coding workflows for Claude Code, Cursor, Codex, Pi and Hermes, with a quality gate before every commit.**

[![npm](https://img.shields.io/npm/v/100xprism?style=flat-square&color=red)](https://www.npmjs.com/package/100xprism) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow?style=flat-square)](https://github.com/rajitsaha/100xprism/blob/main/LICENSE)

</div>

**68 modules**: 28 slash commands (`/gate`, `/commit`, `/pr`, `/push`, `/release`, `/test`, …) and 40 auto-trigger skills (task-triggered playbooks for marketing, SEO, design and more), plus opt-in enforcing hooks, 2 Claude Code plugins, project and CI templates, and a local token-spend dashboard. Only 12 core workflows sit in your context by default; the rest load on demand. [All features →](https://github.com/rajitsaha/100xprism/blob/main/docs/FEATURES.md)

## Prerequisites

| Need | Why | Get it |
|---|---|---|
| Node.js 18+ and npm | The installer | `brew install node` |
| Git | The toolkit lives in a clone at `~/100xprism` | `brew install git` |
| Python 3.10+ | Token-usage collection | `brew install python` |
| Bun | Only for the optional claude-mem plugin | `brew install oven-sh/bun/bun` |
| An AI coding tool | Claude Code, Cursor, Codex, Pi or Hermes | |

On macOS with Homebrew, `100xprism install` offers to install anything missing. A missing prerequisite never aborts the install.

## Install

```bash
npm install -g 100xprism && 100xprism install     # once per machine (macOS, Linux, Windows)
# or, macOS/Linux without npm:
curl -fsSL https://raw.githubusercontent.com/rajitsaha/100xprism/main/get.sh | bash

cd your-project && 100xprism init                 # once per repo: pick your tools; commit the generated files
```

Restart your AI tool, then run `/gate` (quality gate) or `/commit` (gate, stage, conventional commit). `100xprism …` commands run in the terminal; `/…` commands run inside the AI tool. In Codex use `$gate`, in Pi `/skill:gate`, in Cursor ask for "the gate workflow".

## Add Factory and usage history (optional)

[100xPrism Factory](https://github.com/rajitsaha/100xprism-factory) turns an approved plan into a verified release. [prism-ledger](https://github.com/rajitsaha/100xprism-factory/tree/main/prism-ledger) keeps AI spend and token history across tools. One command sets up both, and 100xPrism too:

```bash
uv tool install 100xprism-factory          # or: npm install -g 100xprism-factory
100xprism-factory install                  # installs or updates all three tools, and starts collecting usage
```

After Factory 0.5.0, `install` asks where usage history should live: on this machine only (`--local`), or in a central portal shared by your machines or team (`--portal https://<portal>`). It collects locally first and uploads once you sign in. Factory needs macOS or Linux and a running Docker. To send usage only, without Factory or Docker, follow [Connect machines and people to the portal](https://github.com/rajitsaha/100xprism-factory/blob/main/docs/portal-connect.md).

## Update

```bash
100xprism check                    # is a newer version available?
npm install -g 100xprism@latest    # the launcher
100xprism update                   # pull workflows; add, update and remove generated files everywhere you ran init
```

Restart your AI tool afterwards. In a script or another non-interactive shell, use `~/100xprism/update.sh --yes`: `update` asks for confirmation and skips when nobody answers.

## Uninstall

```bash
100xprism uninstall                # skills, aliases, hooks, catalog, links; keeps your data
100xprism uninstall --projects     # …and generated files in every project you ran init in
100xprism uninstall --purge        # …and all of ~/.100xprism, including token history
npm rm -g 100xprism                # last: npm's own hook only cleans up a little
```

100xPrism deletes only files it can prove it wrote. Your own skills, hooks and a hand-written `AGENTS.md` are never touched, and removed project files are copied to `~/.100xprism/removed-artifacts/` first.

## Troubleshooting

```bash
100xprism audit          # standing context, dead hooks, drift
100xprism audit --fix    # repair dead hook paths, v1 leftovers, a missing catalog
100xprism check          # installed vs latest version
```

| Symptom | Fix |
|---|---|
| `command not found: 100xprism` | `npm install -g 100xprism`; with mise, also `mise reshim node` |
| `npm warn install-scripts … had install scripts blocked` | Harmless: run `100xprism install` (or `update`), which does the same setup. Or `npm install -g --allow-scripts=100xprism 100xprism` |
| `update` prints `Skipped.` | No terminal to answer its prompt: `~/100xprism/update.sh --yes` |
| `Refusing update: ~/100xprism has … changes` | Keep them: `git -C ~/100xprism stash -u`; discard: `git -C ~/100xprism reset --hard && git -C ~/100xprism clean -fd`. Then rerun |
| Slash command not recognized | Restart the AI tool. Catalog modules run as `/100x <slug>`, or install them all with `100xprism optimize --skills=profile` |
| A module is "missing" after `update` | It moved to the catalog: `/100x <slug>` |
| `SessionStart:startup hook error` | A legacy hook: `100xprism audit --fix` |
| `source: no such file: …/100xprism/shell/aliases.sh` | A legacy shell-profile line: `100xprism uninstall`, or delete the line |
| `/gate` fails at the Docker step | The repo has a `Dockerfile`: start Docker Desktop |
| `git commit` blocked by a hook | The enforcing hook wants a passing `/gate` on the current tree: run `/gate`, then commit |
| Codex skill or hook missing | Restart Codex, check `/skills`; hooks need `PRISM_HOOKS=1` at `init`, then trust them in `/hooks` |
| Dashboard says unauthorized | Open it with `100xprism tokens`, which adds the access token |

More: [usage guide › Troubleshooting](https://github.com/rajitsaha/100xprism/blob/main/docs/USAGE.md#troubleshooting).

## Documentation

| Doc | What it covers |
|---|---|
| [Features](https://github.com/rajitsaha/100xprism/blob/main/docs/FEATURES.md) | Every module and slash command, context modes, how each tool receives them, skill packs, token economics |
| [Usage guide](https://github.com/rajitsaha/100xprism/blob/main/docs/USAGE.md) | Per-tool details, project config, CI templates, the dashboard, upgrades, FAQ |
| [Token optimization](https://github.com/rajitsaha/100xprism/blob/main/docs/token-optimization.md) | Retention classes, modes, measuring the always-on footprint |
| [Enforcing hooks](https://github.com/rajitsaha/100xprism/blob/main/hooks/README.md) | gate-on-commit, secret scan, and their switches |
| [Architecture](https://github.com/rajitsaha/100xprism/blob/main/docs/v2-refactor.md) | Why modules replaced workflows + skills |
| [Built with 100xPrism](https://github.com/rajitsaha/100xprism/blob/main/docs/BUILT-WITH.md) | Products built with it, and what changed |
| [Changelog](https://github.com/rajitsaha/100xprism/blob/main/CHANGELOG.md) · [Security](https://github.com/rajitsaha/100xprism/blob/main/SECURITY.md) · [Contributing](https://github.com/rajitsaha/100xprism/blob/main/AGENTS.md) | |

**Companion tools**

| Doc | What it covers |
|---|---|
| [100xPrism Factory](https://github.com/rajitsaha/100xprism-factory) | Plan-to-release automation, and the one-stop installer |
| [prism-ledger](https://github.com/rajitsaha/100xprism-factory/tree/main/prism-ledger) | Long-term usage history and the combined dashboard |
| [Connect machines and people](https://github.com/rajitsaha/100xprism-factory/blob/main/docs/portal-connect.md) | One portal for several machines or a team |
| [Website](https://rajitsaha.github.io/100xprism/) | All three tools in one place |

<div align="center">

Built by [Rajit Saha](https://www.linkedin.com/in/rajsaha/) · If this saves you time, **[star the repo](https://github.com/rajitsaha/100xprism)**.

</div>
