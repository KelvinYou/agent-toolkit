# Agent Toolkit

A Claude Code plugin bundling reusable skills for code review, git commit coordination, diagramming, and design-document generation.

## Structure

```
skills/          — Claude Code skills (SKILL.md + supporting files)
cli/             — Node.js CLI for installing skills from any GitHub repo
.claude-plugin/  — Plugin manifest (plugin.json, marketplace.json)
```

## Install as a plugin

Point Claude Code at this repo as a plugin marketplace, then enable it — see `.claude-plugin/marketplace.json` for the manifest Claude Code reads.

## Skills

| Skill | Purpose |
|---|---|
| `design-doc` | Sizes and drafts the right planning doc — implementation plan, lite/full design doc, or ADR |
| `diagram-flow` | Owns the diagram layer — Mermaid, MDX diagrams, model-first pipelines with derived SVG |
| `git-commit` | Coordinates atomic, safe Git commits across a repo and its submodule graph |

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
