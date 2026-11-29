---
name: factory
description: Run and inspect multi-PR epics through the optional standalone 100xPrism Factory runtime.
category: engineering
tier: on-demand
slash_command: /factory
---

# Factory

Use this skill for multi-PR epics that need dependency planning, independent review, and a live run view. The runtime is [100xPrism Factory](https://github.com/rajitsaha/100xprism-factory).

1. Check that `100xprism-factory --version` works. If the CLI is missing, point the user to the standalone installation guide. Resume after it is installed.
2. Use the project repository and the user's approved epic. Scaffold a run with `100xprism-factory init <run-dir> --repo <repo-path>`, then write the task dependencies and acceptance criteria in `factory.json`.
3. Run `100xprism-factory check <run-dir>` and obtain a clean `review-plan <run-dir>` verdict for the current plan before launching `run <run-dir>`.
4. Use `100xprism-factory status <run-dir>` and `metrics <run-dir>` to follow progress. Open the live console with `100xprism-factory dashboard`.

The standalone CLI owns execution and state. Its current preview covers construction through PR delivery. Use `100xprism-factory dashboard --demo` for simulated deployment, monitoring, and rollback traces.
