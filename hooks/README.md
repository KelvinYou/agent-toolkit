# Plugin hooks

`hooks.json` registers two `Stop` hooks. Both run on every stop in every
project, so both exit 0 silently unless there is something to check. Each one
blocks a stop at most once: the next stop carries `stop_hook_active`, and the
hook lets it through. The agent then has to fix the failure or report the work
as unverified. Requires `python3` (3.9+) on `PATH`; no third-party packages.

| Hook | Acts when | Disable |
|---|---|---|
| `verify_hook.py` | `.claude/verify-hook.json` exists and files matching a check changed this session | `AGENT_TOOLKIT_VERIFY_HOOK=0` or delete the config |
| `deck_hook.py` | the session transcript mentions `.pptx` and a `.pptx` in the project changed this session | `AGENT_TOOLKIT_DECK_HOOK=0` or `{"enabled": false}` in `.claude/deck-lint.json` |

"Changed this session" means modified at or after the creation time of the
session transcript. A deck that git tracks with content unchanged from `HEAD`
is skipped, because a clone or checkout refreshes mtimes. The verify hook also
counts every file in commits made since the session started, so committing
does not skip the gate. It then keeps only files the session edited with an edit
tool or named by project-relative path in a Bash command, so another session in
the same checkout does not trigger it. A file changed only by a script that the
session ran without naming the file is missed.

## verify-hook config

Put this file at `.claude/verify-hook.json` in the project root:

```json
{
  "timeout": 90,
  "checks": [
    {
      "name": "python tests",
      "paths": ["src/**/*.py", "tests/**/*.py"],
      "command": "python3 -m pytest -q",
      "timeout": 180
    },
    {
      "name": "web typecheck",
      "paths": ["web/**/*.ts", "web/**/*.tsx"],
      "exclude": ["web/node_modules/**", "web/.next/**"],
      "command": ["npm", "run", "--silent", "typecheck"],
      "cwd": "web"
    }
  ],
  "guard_tests": ["tests/**/*.py", "web/tests/**/*.ts"]
}
```

| Key | Meaning |
|---|---|
| `timeout` | Default seconds per check (90). |
| `checks[].paths` | Required. Globs relative to the project root. `**` matches across directories; `*` and `?` match within one directory. A check runs if any changed file matches. |
| `checks[].exclude` | Optional globs that take a file out of `paths`. |
| `checks[].command` | Required. A string runs through the shell. A list runs as argv. Exit 0 passes. |
| `checks[].cwd` | Working directory relative to the project root (default `.`). |
| `checks[].timeout` | Seconds for this check; overrides the top-level `timeout`. |
| `checks[].name` | Label used in the block message (default: the command). |
| `guard_tests` | Optional globs for test files. Lines added to matching files are scanned for new skip/only/xfail markers (unittest, pytest, jest/vitest/playwright, Go, Rust). Any marker found blocks the stop. |

Checks run one after another. Keep the sum of check timeouts under the hook's
300 s limit in `hooks.json`. The hook needs a git repository to find changed
files; outside one it does nothing. An invalid config is ignored, with a
one-line note on stderr.

## deck-lint config

See [`skills/deck-lint/SKILL.md`](../skills/deck-lint/SKILL.md).
