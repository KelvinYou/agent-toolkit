# Agent Toolkit

Claude Code plugin providing reusable skills.

## Structure
```
skills/          — Claude Code skills (SKILL.md + supporting files)
cli/             — Node.js CLI for skill management (npm package)
.claude-plugin/  — Plugin manifest
```

## Skills
- `design-doc` — Adaptive planning/design docs (plan, design-lite, design-full, ADR)
- `diagram-flow` — Diagram layer: Mermaid, MDX diagrams, model-first pipelines
- `git-commit` — Conventional commit generation
- `app-dev-workflow` — App development workflow

## CLI Commands (from /cli)
```bash
npm run build      # Bundle with tsup
npm run dev        # Run with tsx
npm run typecheck  # Type-check
```

## Adding New Skills
1. Create `skills/<name>/` with SKILL.md + skill.json + index.ts
2. Update this file
