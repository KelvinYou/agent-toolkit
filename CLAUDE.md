# Agent Toolkit

Claude Code plugin providing reusable skills.

## Structure
```
skills/          — Claude Code skills (SKILL.md + supporting files)
hooks/           — Plugin Stop hooks (auto-loaded from hooks/hooks.json)
cli/             — Node.js CLI for skill management (npm package)
.claude-plugin/  — Plugin manifest
```

## Skills
- `design-doc` — Adaptive planning/design docs (plan, design-lite, design-full, ADR)
- `doc-writing` — Document writing rules plus the correction log behind them
- `diagram-flow` — Diagram layer: Mermaid lint, MDX diagrams, model-first pipelines, render kit
- `git-commit` — Safe atomic commits across a repo and its submodules
- `repo-orchestrator` — Multi-repo integration checks before commit
- `contract-guardian` — Semantic contract review for cross-layer changes
- `session-eval` — Audit agent sessions from transcripts
- `kb-search` — Lexical search + eval over Markdown notes
- `deck-lint` — .pptx readability lint (also used by hooks/deck_hook.py)

## CLI Commands (from /cli)
```bash
npm run build      # Bundle with tsup
npm run dev        # Run with tsx
npm run typecheck  # Type-check
```

## Adding New Skills
1. Create `skills/<name>/` with SKILL.md (+ scripts/, references/, evals/evals.json as needed)
2. Keep it generic: no personal data, private repo names or employer details
3. Update this file and the README table
