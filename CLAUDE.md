# Agent Toolkit

Claude Code plugin providing reusable agents and skills.

## Structure
```
agents/          — Agent definitions (.md with YAML frontmatter)
skills/          — Claude Code skills (SKILL.md + supporting files)
cli/             — Node.js CLI for skill management (npm package)
.claude-plugin/  — Plugin manifest
```

## Agents

### Revamp Team
Full-stack website/app revamp orchestration:
- `revamp-lead` — Team lead: intake, audit synthesis, migration planning
- `site-scanner` — Live URL analysis (Lighthouse, tech stack, SEO)
- `code-auditor` — Source code audit (security, tech debt, dependencies)
- `arch-mapper` — Architecture mapping (DB, API, components, coupling)
- `frontend-dev` — Frontend rewrite execution (worktree isolated)
- `backend-dev` — Backend refactor execution (worktree isolated)
- `qa-engineer` — Testing, validation, acceptance report

## Skills
- `code-review` — Automated code review with rules
- `codebase-search` — Semantic codebase exploration
- `git-commit` — Conventional commit generation
- `github-pr-review` — PR analysis and feedback
- `resume-review` — Multi-perspective resume analysis
- `app-dev-workflow` — App development workflow

## CLI Commands (from /cli)
```bash
npm run build      # Bundle with tsup
npm run dev        # Run with tsx
npm run typecheck  # Type-check
```

## Adding New Agents
1. Create `agents/<name>.md` with YAML frontmatter (name, description, model, tools, etc.)
2. Update this file

## Adding New Skills
1. Create `skills/<name>/` with SKILL.md + skill.json + index.ts
2. Update this file
