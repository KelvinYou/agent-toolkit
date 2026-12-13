---
name: kb-search
description: >
  Search a folder of Markdown notes (a knowledge base, docs folder, wiki export,
  or skills directory) with a deterministic lexical ranker, with no embeddings,
  vector store, or network. Also measure retrieval quality against a golden query
  set and check the notes for broken links and an optional frontmatter contract.
  Use this skill when the user asks "which note covers X", "find where our docs
  explain Y", wants a catalog or index of a notes folder, wants to know whether
  their notes are findable, asks to build or run a retrieval eval, golden set,
  route@1 or hit@3 measurement, or wants to check notes for broken links before
  relying on them. Prefer it over grep when the question is phrased in natural
  language and the answer is "which file". Not for semantic or embedding search,
  and not for editing the notes themselves.
allowed-tools: Bash, Read, Glob, Grep, Write
---

# KB Search

Three small Python scripts over a folder of Markdown notes. They need only the
standard library; PyYAML is optional (full YAML frontmatter and `.yaml` query
files). Without it, frontmatter falls back to flat `key: value` parsing and query
files must be `.json`.

Scripts live in `<kb-search-skill>/scripts/`. Resolve `<kb-search-skill>` in this
order: `${CLAUDE_PLUGIN_ROOT}/skills/kb-search`, then `.agents/skills/kb-search`,
then the directory this `SKILL.md` was loaded from.

## When to use

- **Find the note for a question** in a Markdown corpus without setting up
  embeddings. Results are deterministic, so they are reproducible in CI and easy
  to explain.
- **Measure findability.** Before adding retrieval to an agent, or after
  reorganizing notes, run a golden query set and read route@1, hit@3 and
  no-answer accuracy.
- **Catalog** a notes folder into one table (path, title, type, status, summary)
  that an agent can read before opening any note.
- **Check** notes for broken local links and anchors, and optionally a
  frontmatter contract.

Use grep instead when the user already knows an exact string. Use a real
semantic search when queries share no words with the notes (synonyms,
paraphrase, other languages): this ranker only matches terms.

## How ranking works

Query and note text are tokenized, stop words dropped, and words lightly
stemmed (`-s`, `-es`, `-ing`, `-ation`). Each query term found in a field scores
the field's weight: filename 8, title 8, summary 5, headings 3, body 1. A note
must contain at least `--min-term-coverage` (default 0.5) of the query terms
somewhere. Ties break on `status` (active, draft, superseded), then path. Notes
with `status: superseded` are hidden unless `--include-superseded`.

Per note: title = frontmatter `title`, else first `#` heading, else filename;
summary = frontmatter `summary`, else `description`, else the first paragraph.
Notes with a one-line `summary` rank and catalog much better.

## Commands

Common flags on every script:

| Flag | Meaning |
|---|---|
| `-d, --directory DIR` | Notes folder (required). Subfolders are walked |
| `--root DIR` | Base for reported paths and `expected_paths` (default: `--directory`) |
| `--top-level` | Do not walk subfolders |
| `--exclude GLOB` | Skip matching paths (relative to `--directory`); repeatable |
| `--require-frontmatter` | Only notes that start with `---` frontmatter |

Hidden and `_`-prefixed files and folders, `archive/` and `node_modules/` are
always skipped, so a generated `_catalog.md` never indexes itself.

```bash
# catalog: print, or write <directory>/_catalog.md (or a given path)
python3 <kb-search-skill>/scripts/kb_index.py -d notes/
python3 <kb-search-skill>/scripts/kb_index.py -d notes/ --write-catalog [PATH]

# search: path | title | type | status | summary | score, or --json
python3 <kb-search-skill>/scripts/kb_index.py -d notes/ -q "how do we rotate API keys" --limit 5

# golden-set eval: exit 1 when a rate is below its threshold
python3 <kb-search-skill>/scripts/kb_eval.py -d notes/ --queries notes-queries.json

# link check; --contract also enforces the frontmatter contract
python3 <kb-search-skill>/scripts/kb_check.py -d notes/ [--contract] [--today 2026-01-31]
```

`kb_eval.py` thresholds: `--min-hit-at-3` (0.9), `--min-no-answer` (1.0),
`--min-answer-pass`, `--min-claim-coverage`, `--min-citation-coverage` (all
1.0). It also takes `--limit` and `--min-term-coverage` so you can tune them
against the golden set.

## Query file format

A JSON (or YAML) list of objects. Paths are relative to `--root`.

```json
[
  {"id": "rotate-keys", "query": "how do we rotate API keys",
   "expected_paths": ["security/key-rotation.md"]},
  {"id": "off-topic", "query": "sourdough starter hydration",
   "expect_no_match": true},
  {"id": "deploy-answer", "query": "how is a release rolled back",
   "expected_paths": ["ops/rollback.md"],
   "answer": "Redeploy the previous tag, per [rollback](ops/rollback.md).",
   "required_claims": ["previous tag"],
   "required_citations": ["ops/rollback.md"],
   "scope": ["ops/rollback.md", "ops/deploy.md"]}
]
```

| Field | Meaning |
|---|---|
| `id` | Name shown in miss reports |
| `query` | The question, phrased as a user would ask it |
| `expected_paths` | Notes that count as a correct hit (any one) |
| `expect_no_match` | `true`: the query must return nothing (no `expected_paths`, no answer fields) |
| `answer` | Optional reference answer to grade |
| `required_claims` | Substrings that must appear in `answer` (case and whitespace insensitive) |
| `required_citations` | Paths the answer must link or mention |
| `scope` | Allowed citations; any other linked path is reported out of scope |

Metrics: **route@1** = top result is expected; **hit@3** = an expected note is in
the top `--limit`; **no-answer** = off-topic queries correctly return nothing.

## Workflow

1. Catalog first (`kb_index.py -d DIR`) to see what the corpus holds and which
   notes lack a summary.
2. Search with the user's own wording; open the top hits and answer from them,
   citing paths. If nothing returns, retry with fewer, more specific terms or
   lower `--min-term-coverage`, then fall back to grep.
3. For an eval, write 10–30 queries in users' words (not copied titles), include
   two or three `expect_no_match` queries, and keep the file next to the notes.
   Run it, read each miss, and fix the note (title, summary, headings) rather
   than overfitting the query.
4. Report the numbers and every miss with the expected and actual paths.

## Frontmatter contract (optional)

`kb_check.py --contract` requires, per note:

```yaml
---
type: howto        # concept | howto | reference | explanation | research | field-note
status: active     # draft | active | superseded
summary: One line, at most 240 characters.
updated: 2026-01-31
review_after: 2026-07-31   # optional; a warning once passed
---
```

A `superseded` note must link to its replacement. Without `--contract` the
checker reports only parse errors, broken local links and missing heading
anchors, so it is safe on any Markdown folder.
