FACTORY-ROLE: merge STATE={{STATE}} HEAD={{HEAD}}
An independent reviewer APPROVED head {{HEAD}} of PR {{PR}}. Merge procedure (authorised by the factory owner):
1. Run `gh pr view {{PR}} --json headRefOid,mergeable,mergeStateStatus`. The head must equal {{HEAD}}. If commits were added after the approval, write result.json with state ready_for_review and the new head, then stop.
2. If the PR conflicts with {{TARGET}}, or it is behind in a way that carries semantic risk (for example a migration number collision): rebase, rerun the affected suites under the lock, push, write ready_for_review, and stop. A re-review follows.
3. Otherwise wait for CI (`gh pr checks {{PR}} --watch --interval 60`). Every required check must be green. If one fails, handle it as in step 2.
4. Run `gh pr merge {{PR}} --admin --squash --delete-branch`.
5. Verify that the merge commit is on origin/{{TARGET}}.
6. File ONE follow-up issue listing the unresolved non-blocking findings from {{STATE}}/review-r*.json. Skip this if there are none.
7. Write result.json with state merged.
