FACTORY-ROLE: fix STATE={{STATE}} ROUND={{ROUND}}
Independent review round {{ROUND}} on head {{HEAD}} returned REQUEST_CHANGES. The findings are in {{FINDINGS}}.

Fix EVERY blocking finding:
1. First add or adjust a test that fails on the current head.
2. Get a quick red approval on those tests with `{{ASK}} red_review <prompt-file> --cwd {{WT}}`.
3. Then fix the code, re-run the affected full suites under the lock, and run the lint and format checks.

Also fix the cheap, in-scope non-blocking findings. Record any you defer, with a reason; they become follow-up issues at merge time.

Commit, and push if this is not a local factory. Note what changed for each finding id: on the PR, or in {{STATE}}/fix-r{{ROUND}}.md if local. Then write result.json with state ready_for_review and the new head.
