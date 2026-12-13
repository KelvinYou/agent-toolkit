---
name: session-eval
description: >
  Turn Claude Code session transcripts (~/.claude/projects/<slug>/*.jsonl) into
  reviewable eval records, so recurring agent failure modes get noticed and fed
  back into the project's AGENTS.md / CLAUDE.md. Use this skill when the user
  wants to audit a session that went badly, review the last N sessions, find
  mistakes the agent keeps repeating, check whether an instruction change
  actually stuck, or asks "what went wrong in that session", "why does the
  agent keep doing X", "eval my recent sessions", "audit the agent", or "what
  should I add to CLAUDE.md". Produces mechanical facts and falsifiable signals
  plus empty review fields; it does not grade the session itself and does not
  edit instruction files without the user agreeing to the change.
allowed-tools: Bash, Read, Glob, Grep, Edit
---

# Session Eval

Every other feedback loop in a project audits the code. This one audits the
agent. A bad session leaves its evidence in a JSONL transcript nobody opens, so
the same mistake recurs and the instruction file never learns. This skill turns
transcripts into short Markdown records a human can review in a minute, then
aggregates them so a *pattern* — not a single bad afternoon — drives each
instruction change.

## Ground rules

- **The script reports facts and signals; it never grades.** `judgement`,
  `agents_md_change` and `notes` are written as `null`. Fill them by reading the
  record (and the transcript when needed), never by restating the signals.
- **Signals are falsifiable.** Each one states what would overrule it. Check the
  falsifier before treating a signal as true — the correction matcher and the
  Bash classifier both have known false positives.
- **One session proves nothing.** Propose an instruction change from a single
  record only when the failure is severe and unambiguous. Otherwise wait for the
  monthly rollup to show the signal recurring.
- **Records hold prompt excerpts and truncated tool inputs.** Keep the output
  directory out of version control (suggest adding `.agent-evals/` to
  `.gitignore`) and do not paste record contents into public places.
- Transcripts are read-only input. Never modify or delete them.

## Running it

The script is stdlib-only Python 3.10+, bundled at `scripts/session_eval.py`
next to this file. Run it from the project directory whose sessions you want;
it derives the transcript folder from the cwd using Claude Code's slug rule
(every non-alphanumeric character of the absolute path becomes `-`).

```bash
SE=<path-to-this-skill>/scripts/session_eval.py

python3 "$SE" --list                  # sessions on disk: recent-0, recent-1, …
python3 "$SE"                         # eval the latest session (recent-0)
python3 "$SE" --session recent-2      # or a session-id prefix, or a .jsonl path
python3 "$SE" --last 10               # backfill the 10 most recent sessions
python3 "$SE" --rollup 2026-08        # signal frequencies for a month
```

| Flag | Effect |
| :--- | :--- |
| `--cwd DIR` | Read another project's transcripts (default: current directory) |
| `--out DIR` | Where records go (default: `<cwd>/.agent-evals/`) |
| `--force` | Regenerate and wipe review fields already filled in |
| `--rollup YYYY-MM` | Aggregate existing records; also writes `rollup-YYYY-MM.json` |
| `--corrections PATH` | Optional corrections log (see below); alone prints recurrence, with `--rollup` adds that month's numbers |
| `--json` | JSON output for `--rollup` / `--corrections` |

`CLAUDE_PROJECTS_DIR` overrides `~/.claude/projects`. Note: the session you are
running in is usually `recent-0`; when the user means "the previous session",
use `recent-1` and confirm against `--list` titles.

Regenerating a record is safe: filled review fields are preserved unless
`--force` is passed.

## Workflow

### 1. Audit one bad session

1. `--list`, identify the session with the user (title, time, prompt count).
2. Generate the record, then read it. Start with the negative signals and the
   *Falsified by* line under each.
3. Open the transcript only where a signal needs confirming — search it for the
   turn numbers listed under *Failed calls* or *Mutations*. Do not dump the
   transcript into the conversation.
4. Fill the review fields (with the user's agreement on the judgement):
   - `judgement`: `success` | `partial` | `failure`
   - `agents_md_change`: the single instruction that would have prevented the
     worst thing in the transcript, or `none`
   - `notes`: one or two lines of evidence
   - `reviewed: true`

### 2. Review the last N sessions

1. `--last N` (10 is a good default).
2. Triage by `suggested_judgement`: `review-first` before `looks-clean`; skip
   `n/a` (conversational sessions).
3. Review the `review-first` records as in step 1; spot-check one `looks-clean`
   record so the classifier's blind spots stay visible.

### 3. Find recurring failure modes

Run `--rollup YYYY-MM`. A negative signal above the threshold share (50% by
default, marked in the output) is an instruction bug, not bad luck. Cross-check
with the `proposed_agents_md_changes` collected from reviewed records — the same
proposal appearing in several records is the strongest evidence available.

## Turning findings into rule changes

Read `references/signals.md` for what each signal means and the usual
instruction fix. Then:

1. **Find the existing rule first.** Grep AGENTS.md / CLAUDE.md (and any docs
   they route to) for the behaviour. If a rule exists and the failure still
   recurs, the rule is unclear, buried, or unreachable — rewrite or move it
   rather than adding a duplicate.
2. **Write the smallest specific instruction.** Name the trigger and the
   required action ("After editing files, run `make test` before reporting
   done"), not a virtue ("be careful").
3. **Prefer enforcement over prose** when a check can be mechanical: a hook, a
   CI check or a test catches what an instruction only asks for. Suggest it
   when the rollup shows a prose rule already failed.
4. **Propose, don't apply.** Show the user the diff to the instruction file and
   the records that justify it; edit only after they agree.
5. **Close the loop.** Next month's rollup should show the signal's share
   falling. If it does not, the change did not work — say so.

## Optional: corrections log

Some projects keep a log of times the human corrected the agent. If it uses the
format below (a file, or a directory of `*.md` files), `--corrections PATH`
reports how often a correction *class* repeats — the direct measure of whether
earlier instruction fixes held. Projects without such a log simply omit the
flag.

```markdown
## 2026-08-03 — Reported done without running tests
**Class:** skip-verification
```

## Tuning

Thresholds are a named block at the top of the script
(`CHURN_CALLS_PER_PROMPT`, `ERROR_LOOP_SAME_TOOL`, `BUG_SHARE_THRESHOLD_PCT`,
…). The Bash classifier recognises common test/lint/build commands across
ecosystems; if a project verifies with a custom command (e.g. `just check`),
extend `_BASH_VERIFY` in a copy of the script, otherwise every session in that
project reports `unverified-mutation`.
