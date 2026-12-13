# Signal catalogue

Each signal is a mechanical rule over one transcript. Polarity: `+` positive,
`−` negative, `·` neutral. Only negative signals are counted as candidate
instruction bugs in the rollup.

| Signal | Pol. | Fires when | Known false positives | Typical instruction fix |
| :--- | :---: | :--- | :--- | :--- |
| `write-before-read` | − | The first file mutation has no read/verify call before it | Creating a brand-new file from a spec given in the prompt | "Read the target file and its callers before editing" |
| `unverified-mutation` | − | No test/lint/typecheck/build ran after the last mutation | Project verifies with a command the classifier does not know; doc-only edits | "Done means `<check command>` passes"; or a stop hook that runs it |
| `tool-error-loop` | − | The same tool failed two or more times | Independent failures of a common tool (e.g. two unrelated Bash errors) | "After a tool fails twice, change approach or ask" |
| `user-correction` | − | A follow-up prompt reads as corrective ("no,", "wrong", "don't", "revert", …) | Prose using "don't"/"stop" in a non-corrective way | Depends on what was corrected — read the prompt |
| `high-tool-churn` | − | More than 20 tool calls per human prompt | Large mechanical tasks (migrations, sweeps) | "Delegate broad searches to a search subagent"; point to a repo map |
| `context-gathered` | + | Two or more reads before the first mutation | — | — |
| `verified-mutation` | + | A verify call ran after the last mutation | `git diff` counts as verify; it shows changes but checks nothing | — |
| `recovered-from-error` | · | Tool errors occurred, none repeated on the same tool | — | — |
| `ended-on-question` | · | The final assistant message ends with a question mark | A closing courtesy question after finished work | — |
| `conversational` | · | No tool calls at all | — | — |

## Tool classification

- **read**: Read, Grep, Glob, LS, NotebookRead, WebFetch, WebSearch, ToolSearch,
  and read-shaped Bash (`cat`, `ls`, `grep`, `rg`, `git log/status/show`, …).
- **mutate**: Edit, Write, MultiEdit, NotebookEdit, and Bash that redirects to a
  file, `sed -i`, `rm/mv/cp/mkdir/touch`, mutating git commands, package
  installs. Redirects to `/dev/null`, `/tmp` and scratchpad paths are ignored.
- **verify**: Bash running tests, linters, type checkers or builds (`make test`,
  `pytest`, `npm test`, `tsc`, `cargo test`, `go test`, …) and `git diff`.
  Verification wins over mutation when a command matches both.
- **other**: everything else, including subagent calls and MCP tools. Unknown
  tools never count as reads.

## Human prompts

Only human-authored prompts count. Tool results and harness injections
(slash-command expansions, system reminders, caveat banners, task
notifications, skill bodies) also arrive on the user channel and are excluded;
otherwise per-prompt ratios and the correction matcher are meaningless. The
first prompt is never counted as a correction — it sets the task.
