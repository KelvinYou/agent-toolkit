# Agent Toolkit

A Claude Code plugin bundling reusable skills and Stop hooks for git and multi-repo coordination, contract review, diagramming, design docs, agent-session audits, knowledge search and deck linting.

## Structure

```
skills/          — Claude Code skills (SKILL.md + supporting files)
hooks/           — Plugin Stop hooks (hooks.json + scripts)
cli/             — Node.js CLI for installing skills from any GitHub repo
.claude-plugin/  — Plugin manifest (plugin.json, marketplace.json)
```

## Install as a plugin

Point Claude Code at this repo as a plugin marketplace, then enable it — see `.claude-plugin/marketplace.json` for the manifest Claude Code reads.

## Skills

| Skill | Purpose |
|---|---|
| `design-doc` | Sizes and drafts the right planning doc — implementation plan, lite/full design doc, or ADR |
| `doc-writing` | Writes and fixes documents using rules drawn from a running log of past corrections |
| `diagram-flow` | Owns the diagram layer — Mermaid lint, MDX diagrams, model-first pipelines, and a spec-driven render kit for PNG/GIF explainer figures |
| `git-commit` | Coordinates atomic, safe Git commits across a repo and its submodule graph |
| `repo-orchestrator` | Read-only multi-repo integration checks — pointers, dirty state, child-before-parent order — then hands off to `git-commit` |
| `contract-guardian` | Reviews cross-layer changes for semantic contract drift: schema owners/consumers, migrations, config provenance, public/private boundary |
| `session-eval` | Turns Claude Code session transcripts into eval records so recurring agent failure modes feed back into rules |
| `kb-search` | Deterministic lexical catalog, search and golden-set eval over a Markdown notes folder (no embeddings) |
| `deck-lint` | Lints `.pptx` decks for readability (body size, focal point, rhythm) with per-project thresholds |

## Hooks

`hooks/hooks.json` registers two Stop hooks (details and config formats in `hooks/README.md`):

- **verify** — runs the project's checks for files changed this session; opt-in via `.claude/verify-hook.json`, silent without it.
- **deck** — blocks finishing while a `.pptx` changed this session fails `deck-lint`; turn off with `{"enabled": false}` in `.claude/deck-lint.json`.

## CLI

`cli/` is a standalone npm package (`skills`) for installing any of these skills — or skills from another compatible repo — into a project's `.agents/skills/` directory.

```bash
npx skills add KelvinYou/agent-toolkit --skill git-commit
npx skills add KelvinYou/agent-toolkit --skill all
npx skills list
npx skills remove git-commit
```

See `cli/README.md` for full command reference.

### Building the CLI

```bash
cd cli
npm run build      # bundle with tsup
npm run dev         # run with tsx
npm run typecheck   # type-check only
```

## Adding new skills

1. Create `skills/<name>/` with a `SKILL.md` (plus any supporting scripts/references)
2. Update this README's skills table
