---
name: repo-orchestrator
description: >
  Coordinate multi-repository development: a parent repository with Git
  submodules, nested independent repositories, and child repos that deploy on
  their own. Use this skill whenever the user asks to sync the workspace with its
  remotes, sync or bump submodules,
  check whether a parent pointer is correct, prepare a release or integration
  check, review whether a cross-repo change is safe to commit, finish work
  spread across several repositories, inspect dirty submodule state, explain
  why the parent is dirty after a submodule change, or verify the correct order
  of child tests, child commits, and parent-pointer updates—even when they do
  not explicitly say "orchestrate", "submodule", or "release". This skill
  prepares and validates the integration read-only; explicit commit or push
  requests hand off to git-commit after the checks pass.
allowed-tools: Bash, Read, Glob, Grep
---

# Repo Orchestrator

A project made of several repositories is not just its root checkout. A parent
commit records each submodule's pointer (gitlink), not the submodule's files.
Some nested repositories may be independent, with no pointer recorded by the
parent at all, and some children may deploy on their own schedule.
Implementation for one feature can be spread across several of them. The
purpose of this skill is to make that integration state visible and verifiable
before any irreversible Git operation.

## Ownership boundary

This skill owns integration preflight, dependency mapping, verification
planning, and handoff. It does not own domain analysis or single-repository
commit writing.

- Use `contract-guardian`, where available, for a deep review of schema,
  cross-language, config, or public/private contracts that the change crosses.
- Use a test, debugging, or refactoring skill for implementation work.
- When the user explicitly asks to commit, hand the clean, verified change set
  to `git-commit`; do not silently stage, commit, amend, or push here. Do not
  run the full integration gate first on that path: `git-commit` owns the
  bounded `quick`/explicit `full` choice.

## Operating contract

1. Default to read-only inspection. Do not run `git add`, `git commit`,
   `git reset`, `git checkout`, `git clean`, `git push`, or
   `git submodule update` unless the user explicitly authorizes that exact
   state change.
2. Preserve user work. A dirty submodule is evidence to report, not a reason to
   reset, stash, discard, or overwrite it.
3. Keep the normal integration preflight local. Only the remote sync workflow
   fetches, when the user asks to sync with remotes. When one repository is
   missing or has an access problem, report it and continue with the others.
4. Read the project's agent instructions (`AGENTS.md`, `CLAUDE.md`) and
   architecture docs before judging a cross-layer change. They define which
   repositories exist, which are public or private, which deploy
   independently, and which commands are the check gates. Treat them as the
   repository contract while flagging contradictions in plans, README files,
   or skill references.
5. Use `[Status: OK]`, `[Status: Warning]`, `[Status: Critical]`, and
   `[Status: Expected]` (the last for an intentional boundary such as a private
   repository that is not checked out), or the project's own vocabulary if it
   defines one.
6. Never report a parent pointer as clean merely because the gitlink changed.
   Inspect the child worktree separately and distinguish committed child HEAD
   from uncommitted files.

## When to trigger

Trigger for requests such as:

- "check whether this change is safe to commit" (across repos)
- "sync everything with the remote"
- "sync / bump the submodule"
- "I've made changes in two repos, help me wrap it up"
- "prepare the release / integration check"
- "check whether the parent pointer is correct"
- "run a preflight before commit"
- "why is the main repo dirty after the submodule change?"

Do not trigger for an isolated code edit or a normal one-repo commit unless the
user also asks for repository coordination.

## Workflow

### Sync with remotes

1. From the workspace root, run
   `python3 <repo-orchestrator-skill>/scripts/remote_sync_preflight.py --fetch`.
   It covers the root and its configured submodules; add `--also <dir>` for each
   nested independent repository. It fetches each current branch's upstream
   concurrently and prints one row per repository with branch state,
   ahead/behind counts, and local changes that overlap incoming files. `paths`
   uses Git's two-column status: `M ` staged, ` M` unstaged, `??` untracked.
   Without `--fetch` it reads local refs only.
2. On an authentication failure, let the user refresh their credentials or
   fetch with the Git client they normally use, then rerun without `--fetch` to
   read the refreshed refs. Continue with the other repositories meanwhile.
3. Process `can-fast-forward` rows from parent to child. Confirm the branch is
   still the one reported, then run
   `git -C <repo> -c submodule.recurse=false merge --ff-only --no-autostash --no-overwrite-ignore '@{upstream}'`.
   If the parent advances, rerun the local preflight before its children. Treat
   an overlap or a Git refusal as a blocker and leave the index and worktree
   alone. Leave ahead, diverged, detached and unavailable branches to the user.
   Stashes, commits, pushes and pointer bumps still need explicit authorization.
4. Rerun without `--fetch`, check `git submodule status --recursive` for pointer
   drift, and report the verified outcomes and remaining blockers.

### 1. Discover the repository graph

Run the smallest set of read-only checks needed to establish the state:

```bash
git status --short --branch
git submodule status --recursive
git config --file .gitmodules --get-regexp 'path|url'
git log --oneline -8
```

For every initialized submodule, run its own status and recent-history checks:

```bash
git -C <submodule> status --short --branch
git -C <submodule> log --oneline -5
```

A nested independent repository (its own `.git`, ignored by the parent, no
gitlink recorded) must be inspected separately. First confirm its real
toplevel with `git -C <dir> rev-parse --show-toplevel`: Git commands inside an
ordinary ignored directory silently resolve to the parent repository.

If a repository is absent or uninitialized, report whether that is expected:

- a private repository that the docs say may be missing in a public checkout
  is `[Status: Expected]` for checks that do not need it, and
  `[Status: Warning]` or `[Status: Critical]` only when the requested
  operation needs it;
- a public submodule the project depends on being absent is a real
  repository error, and it blocks any integration check that depends on it.

### 2. Build a change map

For each dirty or recently changed repository, record:

| Field | Meaning |
|---|---|
| Repo | path and role (root, submodule, nested independent repo) |
| Recorded pointer | gitlink recorded by the parent; none for an independent repo |
| Actual HEAD | child commit currently checked out |
| Worktree | clean, modified, untracked, or unavailable |
| Changed areas | data, pipeline, web/UI, skills, docs, config, tests |
| Next gate | the narrowest relevant validation command |

A parent pointer update is only ready when the child's worktree changes are
committed in the child repository. If the child is dirty, show the files and
state that the parent can only record the current commit, not the uncommitted
files.

A child that deploys independently from its own default branch (a website, a
service, a published package) does not need its pointer to follow every child
commit. Propose a bump only when the parent actually consumes the new content
(it reads that child's data, imports its code, or pins it for a release) or
the user asks; otherwise report the drift and leave the pointer as is.

Use recent commit subjects and path-level diffs to infer intent; do not rely on
the submodule bump message alone. A data refresh, a pipeline change, and a UI
redesign have different verification needs even if all end as one gitlink.

### 3. Check cross-repo contracts (standalone integration/release path)

Before proposing a parent bump, check the invariants the project's docs
declare. Typical ones:

- The always-loaded agent entry point stays short and other agent files do not
  become competing copies of it.
- Architecture docs and plans agree on implemented versus proposed layers.
  Flag stale status claims instead of silently editing historical docs.
- A schema, its template, and its migration/lint logic move together.
- Tunable thresholds live in the project's config file; do not accept new
  magic numbers in scripts or skills.
- One language owns each calculation; a consumer in another language reads the
  result and must not reimplement it.
- Public repositories and public submodules must not receive private records,
  balances, credentials, or profile data.
- If skills live in one canonical tree with links or a lock file elsewhere,
  those stay consistent when skill packages move.
- A missing field is not automatically zero, failure, or permission to invent a
  value.

If a change crosses languages, config, docs, and a submodule, list the
source-of-truth chain, impacted consumers, fixtures, and required tests, or
hand that part to `contract-guardian`.

### 4. Select verification gates

Prefer narrow, local gates based on changed paths. Do not run a costly or
networked pipeline merely because a repository exists.

These gates apply when the user asks for a standalone integration, release, or
submodule preflight. For an explicit commit request, stop after the smallest
integration map needed for handoff and let `git-commit` run its default quick
lane; only run the full gates when the user requested full validation or
selected it after a quick-lane timeout.

Order matters: **validate the child, commit the child, then record the pointer
in the parent, then validate the parent against the new pointer.** Repeat from
the deepest nested child upward.

Per repository, read that repository's own `AGENTS.md`/README, package
metadata, Makefile, or CI config before running anything, and classify its
change:

- config/scripts change: the repository's documented doctor/test target;
- schema, thresholds, migration change: add lint and focused tests, and a
  migration dry-run when one exists;
- report or cross-language contract change: producer tests, contract fixture
  tests, and the consumer's typecheck; verify exit-code behavior;
- data refresh: freshness, schema, dated provenance, and scope; never treat a
  fresh file as proof the analysis is valid, and never fabricate missing
  layers;
- pipeline/backtest/integrity change: unit tests plus the narrow invariant
  checks the repository documents;
- web/UI change: typecheck, lint/build, and browser or mobile QA when visual
  output matters; a passing typecheck is not visual proof;
- external side effects (calendar, email, deploy hooks): inspect dry-run
  behavior, idempotency, and what a rerun touches;
- skill/docs change: referenced paths, frontmatter, trigger ownership, privacy
  placeholders, and stale terminology;
- mixed: run the union of the relevant gates and call out expensive checks not
  run.

A report or synthesis step is not a substitute for the test target; report
which gates were actually run and which were skipped.

### 5. Produce the integration report

Always return a compact report in this order:

```markdown
## Integration preflight
[Status: OK/Warning/Critical/Expected] one-line conclusion

### Repository map
| Repo | Recorded pointer | Actual HEAD | Worktree | Impact |
|---|---|---|---|---|

### Contract checks
- [Status: OK] ...
- [Status: Warning] ...

### Verification
- `command` — passed / failed / skipped (reason)

### Blockers
- none, or exact file/repo and why it blocks

### Safe next actions
1. ...
2. ...

### Handoff
If the user asked to commit: `git-commit` can now stage the listed files.
Otherwise: stop after the report and wait for authorization.
```

The report must distinguish facts from recommendations. Include exact paths and
commands, but do not hide a dirty worktree behind a generic "ready to commit".

### 6. Handoff and stopping rules

Hand off to `git-commit` only when:

- the user explicitly requested a commit;
- all required child changes are committed, or the user knowingly accepts a
  pointer-only state;
- no Critical contract or verification blocker remains;
- the report names the exact files/repositories in scope.

If the user only asked for a preflight, stop after the report. If a submodule is
dirty, unavailable, or ahead of its recorded pointer, explain the smallest safe
next step; do not repair it silently.

## Common failure patterns

- **"The parent is clean"** while a child has untracked files: inspect every
  submodule independently.
- **Bumping before validating the child**: validate the child commit first, then
  record the gitlink in the parent.
- **Bumping an independently deployed child on every commit**: bump only when
  the parent consumes the change.
- **Git commands resolving to the wrong repo**: confirm the toplevel of a
  nested directory before trusting its status.
- **Running the full pipeline for a data-only refresh**: use freshness/schema
  checks first and reserve expensive analysis for code/pipeline changes.
- **Calling a report step a full CI gate**: it does not replace the test target.
- **Fixing historical documents in place**: flag stale docs and preserve audit
  records unless the user asks for a documentation update.
- **Committing a public/private boundary violation**: stop and identify the
  offending path before any staging or pointer update.

## Completion criteria

The skill has done its job when the user can answer, from one report:

1. Which repositories changed and whether each worktree is clean.
2. Which parent pointers are recorded versus pending.
3. Which contracts and consumers are affected.
4. Which verification gates passed, failed, or were intentionally skipped.
5. What exact next action is safe, and whether `git-commit` may take over.
