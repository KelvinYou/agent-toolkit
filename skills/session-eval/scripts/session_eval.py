#!/usr/bin/env python3
"""Turn Claude Code session transcripts into reviewable eval records.

Claude Code appends one JSON object per line to
`~/.claude/projects/<slugified-cwd>/<session-uuid>.jsonl`. That file is the
only durable record of how an agent session actually went, and almost nobody
opens it — so the same failure mode recurs and the project's agent
instructions (AGENTS.md / CLAUDE.md) never learn anything.

Design:

  * The script writes **facts and signals only**. Every signal is a mechanical
    rule over the transcript, and the record states what would falsify it.
  * `judgement`, `agents_md_change` and `notes` are written as null. A
    generator that graded its own transcript would be the auditor writing to
    what it audits; a human (or a separate reviewing agent) fills them in.
  * Regenerating a record rewrites the facts but preserves review fields that
    already have values (unless --force).
  * Stdlib only: an eval is most useful exactly when the project's virtualenv
    or toolchain is the thing that broke.

Usage (run from the project directory, or pass --cwd):
    session_eval.py                      # eval the latest session
    session_eval.py --session recent-1   # the one before it
    session_eval.py --session 3f2a9c     # by session-id prefix, or a .jsonl path
    session_eval.py --last 10            # backfill the 10 most recent sessions
    session_eval.py --list               # what transcripts exist for this project
    session_eval.py --rollup 2026-08     # monthly signal frequencies (+ rollup-2026-08.json)
    session_eval.py --corrections FILE   # recurrence report for a corrections log (optional)

Records go to `<cwd>/.agent-evals/` unless --out is given. They contain prompt
excerpts and truncated tool inputs; keep the directory out of version control
unless you have reviewed what it holds.

Environment:
    CLAUDE_PROJECTS_DIR   override ~/.claude/projects
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

PROJECTS_DIR = Path(os.environ.get("CLAUDE_PROJECTS_DIR") or Path.home() / ".claude" / "projects")
DEFAULT_OUT_DIRNAME = ".agent-evals"

# Signal thresholds. One named block, no bare numbers downstream.
CONTEXT_READS_BEFORE_WRITE = 2   # reads needed before a mutation to count as "looked first"
CHURN_CALLS_PER_PROMPT = 20      # tool calls per human prompt above which churn is flagged
ERROR_LOOP_SAME_TOOL = 2         # repeats of the same failing tool that count as a loop
PROMPT_EXCERPT_CHARS = 400       # how much of a human prompt the record keeps
MUTATIONS_SHOWN = 15             # mutations listed before the tail is summarised
BUG_SHARE_THRESHOLD_PCT = 50.0   # monthly share above which a signal is an instruction bug, not a one-off
LIST_LIMIT = 30                  # transcripts shown by --list


# ===========================================================================
# Transcript parsing (facts only, no judgement)
# ===========================================================================

# Only three buckets matter for the signals: did the agent look before it
# wrote, and did it check after. Anything else is "other" — an unclassified
# tool must never silently count as a read, or write-before-read stops firing
# as new tools appear.
READ_TOOLS = frozenset(
    {"Read", "Grep", "Glob", "NotebookRead", "WebFetch", "WebSearch", "ToolSearch", "LS"}
)
MUTATE_TOOLS = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})

# Bash is whichever bucket the command happens to be. First match wins, so
# verification beats mutation ("make test" writes caches, but its purpose is
# checking). Extend _BASH_VERIFY with your project's own check commands.
_BASH_VERIFY = re.compile(
    r"\b(make\s+(test|tests|lint|check|typecheck|verify|ci)|pytest|unittest|tox\b|"
    r"(npm|pnpm|yarn|bun)\s+(run\s+)?(test|typecheck|lint|build|check)|"
    r"tsc\b|ruff\b|mypy\b|pyright\b|eslint\b|biome\b|"
    r"cargo\s+(test|check|clippy|build)|go\s+(test|vet|build)|"
    r"gradle\w*\s+(test|check|build)|mvn\w*\s+(test|verify)|"
    r"git\s+diff)\b"
)
_BASH_MUTATE = re.compile(
    r"(>>?\s*[^&|\s]|\bsed\s+-i|\b(rm|mv|cp|mkdir|touch|chmod)\b|"
    r"\bgit\s+(commit|add|push|checkout|reset|restore|stash|merge|rebase|rm)\b|"
    r"\b(npm|pnpm|yarn)\s+(i|install|ci|add)\b|\bpip3?\s+install\b|\btee\b)"
)
_BASH_READ = re.compile(
    r"^\s*(cat|head|tail|less|ls|find|grep|rg|wc|sed\s+-n|awk|jq|du|stat|diff|tree|"
    r"git\s+(log|status|show|blame|ls-files)|echo|python3?\s+-c)\b"
)
# Redirects that write nothing anybody cares about. Left in, they turn every
# `grep … 2>/dev/null` into a "mutation".
_NOISE_REDIRECT = re.compile(
    r"(\d?>>?\s*/dev/null|\d?>&\d|"
    r">>?\s*(/private)?/tmp/\S*|>>?\s*\S*scratchpad\S*)"
)


def classify_tool(name: str, tool_input: dict) -> str:
    """Return one of read / mutate / verify / other."""
    if name in MUTATE_TOOLS:
        return "mutate"
    if name in READ_TOOLS:
        return "read"
    if name == "Bash":
        cmd = _NOISE_REDIRECT.sub(" ", str(tool_input.get("command", "")))
        if _BASH_VERIFY.search(cmd):
            return "verify"
        if _BASH_MUTATE.search(cmd):
            return "mutate"
        if _BASH_READ.match(cmd):
            return "read"
    return "other"


@dataclass
class ToolCall:
    name: str
    kind: str  # read / mutate / verify / other
    summary: str  # truncated, single-line rendering of the input
    is_error: bool | None = None  # None until the matching tool_result is seen
    turn: int = 0


@dataclass
class Turn:
    index: int
    role: str
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class Session:
    session_id: str
    path: Path
    project: str = ""
    git_branch: str = ""
    models: list[str] = field(default_factory=list)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    turns: list[Turn] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    ai_title: str = ""
    output_tokens: int = 0

    @property
    def short_id(self) -> str:
        return self.session_id[:8]

    @property
    def user_prompts(self) -> list[str]:
        """Human-authored prompts only.

        Tool results and harness injections (slash-command expansions, system
        reminders, caveat banners) also arrive as `role: user`. Counting them
        makes per-prompt ratios meaningless and lets injected prose trip the
        correction matcher.
        """
        return [t.text.strip() for t in self.turns
                if t.role == "user" and t.text.strip() and not is_injected(t.text)]

    @property
    def tool_errors(self) -> list[ToolCall]:
        return [c for c in self.tool_calls if c.is_error]

    @property
    def duration_min(self) -> float | None:
        if not (self.started_at and self.ended_at):
            return None
        return round((self.ended_at - self.started_at).total_seconds() / 60, 1)

    @property
    def model(self) -> str:
        return self.models[-1] if self.models else "unknown"


_INJECTED_PREFIX = (
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<command-name>",
    "<command-message>",
    "<command-args>",
    "<system-reminder>",
    "<user-prompt-submit-hook>",
    "Caveat:",
    "[Request interrupted",
    "API Error",
    "<task-notification>",
    "Another Claude session sent a message:",
    "Base directory for this skill:",
    # A bare attachment echo. `[Image #6] fix the button` is a real prompt.
    "[Image: ",
)
# A skill body injected by a slash command opens with its own H1 + dash title.
_INJECTED_SKILL_BODY = re.compile(r"^#\s*/[a-z0-9-]+\s+[—-]")


def is_injected(text: str) -> bool:
    """True when a `role: user` turn was written by the harness, not the human."""
    stripped = text.lstrip()
    return stripped.startswith(_INJECTED_PREFIX) or bool(_INJECTED_SKILL_BODY.match(stripped))


def _truncate(s: object, n: int = 120) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _summarise_input(tool_input: object) -> str:
    """One-line rendering of a tool input — never the full input.

    Transcripts hold file contents and private data; an eval record is a
    durable artifact. Truncation here is the redaction boundary.
    """
    if not isinstance(tool_input, dict):
        return _truncate(tool_input)
    for key in ("command", "file_path", "pattern", "path", "query", "url", "prompt", "skill"):
        if key in tool_input:
            return _truncate(tool_input[key])
    return _truncate(json.dumps(tool_input, ensure_ascii=False))


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_session(path: Path) -> Session:
    """Read one transcript into a Session.

    Malformed lines are skipped: a live session may have a half-written last
    line, and that is the session you most want to look at.
    """
    session = Session(session_id=path.stem, path=path)
    pending: dict[str, ToolCall] = {}
    turn_index = 0

    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        kind = obj.get("type")
        if kind == "ai-title" and obj.get("aiTitle"):
            session.ai_title = obj["aiTitle"]
            continue
        if kind not in ("user", "assistant"):
            continue

        ts = _parse_ts(obj.get("timestamp"))
        if ts:
            session.started_at = session.started_at or ts
            session.ended_at = ts
        if obj.get("cwd"):
            session.project = Path(obj["cwd"]).name
        if obj.get("gitBranch"):
            session.git_branch = obj["gitBranch"]

        message = obj.get("message") or {}
        role = message.get("role") or kind
        if role == "assistant":
            model = message.get("model")
            if model and model not in session.models:
                session.models.append(model)
            session.output_tokens += (message.get("usage") or {}).get("output_tokens") or 0

        content = message.get("content")
        turn_index += 1
        turn = Turn(index=turn_index, role=role)

        if isinstance(content, str):
            turn.text = content
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    turn.text += block.get("text", "")
                elif btype == "tool_use":
                    name = block.get("name", "?")
                    tool_input = block.get("input") or {}
                    call = ToolCall(
                        name=name,
                        kind=classify_tool(name, tool_input if isinstance(tool_input, dict) else {}),
                        summary=_summarise_input(tool_input),
                        turn=turn_index,
                    )
                    turn.tool_calls.append(call)
                    session.tool_calls.append(call)
                    if block.get("id"):
                        pending[block["id"]] = call
                elif btype == "tool_result":
                    call = pending.pop(block.get("tool_use_id", ""), None)
                    if call is not None:
                        # `is_error` is absent on success in some versions.
                        call.is_error = bool(block.get("is_error"))

        session.turns.append(turn)

    return session


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def project_slug(cwd: Path | str) -> str:
    """Claude Code's project-directory slug: every non-alphanumeric char → '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def transcript_dir(cwd: Path | str) -> Path:
    return PROJECTS_DIR / project_slug(cwd)


def list_transcripts(cwd: Path | str, include_sidechains: bool = False) -> list[Path]:
    """Transcript files for a working directory, newest mtime first."""
    d = transcript_dir(cwd)
    if not d.is_dir():
        return []
    files = [p for p in d.glob("*.jsonl") if p.stat().st_size > 0]
    if not include_sidechains:
        files = [p for p in files if not p.name.startswith("agent-")]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def resolve_transcript(cwd: Path | str, ref: str) -> Path | None:
    """Resolve a path, `recent`, `recent-N` (0-indexed), or a session-id prefix."""
    p = Path(ref).expanduser()
    if p.is_file():
        return p
    files = list_transcripts(cwd)
    if not files:
        return None
    if ref == "recent":
        return files[0]
    m = re.fullmatch(r"recent-(\d+)", ref)
    if m:
        idx = int(m.group(1))
        return files[idx] if idx < len(files) else None
    matches = [f for f in files if f.stem.startswith(ref)]
    return matches[0] if len(matches) == 1 else None


# ===========================================================================
# Signals
# ===========================================================================

# A correction is the highest-signal event in a transcript: the human had to
# intervene. Matching is intentionally narrow — every pattern needs corrective
# framing, because a bare "no" is far too common in normal prose.
_CORRECTION = re.compile(
    r"(^|\s)(no[,.\s]|nope\b|wrong\b|that'?s not\b|don'?t\b|stop\b|revert\b|undo\b|"
    r"actually,|i said\b|not what i\b|"
    r"不对|不是这个|别|错了|撤销|回退|我说的是)",
    re.I,
)

# (code, polarity, statement, falsifier). The falsifier tells a reviewer what
# to check to overrule the signal.
Signal = tuple[str, str, str, str]

NEGATIVE_SIGNALS = frozenset(
    {"write-before-read", "unverified-mutation", "tool-error-loop", "user-correction", "high-tool-churn"}
)


def derive_signals(s: Session) -> list[Signal]:
    out: list[Signal] = []
    kinds = [c.kind for c in s.tool_calls]
    prompts = s.user_prompts

    if not s.tool_calls:
        out.append(("conversational", "neutral",
                    "No tool calls — advice/discussion session, nothing to verify.",
                    "A tool_use block anywhere in the transcript."))

    first_mutate = next((i for i, k in enumerate(kinds) if k == "mutate"), None)
    if first_mutate is not None:
        reads_before = sum(1 for k in kinds[:first_mutate] if k in ("read", "verify"))
        if reads_before == 0:
            out.append(("write-before-read", "negative",
                        f"First mutation ({s.tool_calls[first_mutate].name}) ran with zero prior "
                        "reads — the change was made against assumed file contents.",
                        "A Read/Grep/Glob or read-shaped Bash call before that index."))
        elif reads_before >= CONTEXT_READS_BEFORE_WRITE:
            out.append(("context-gathered", "positive",
                        f"{reads_before} read calls preceded the first mutation.",
                        "Recount reads before the first mutate index."))

        last_mutate = max(i for i, k in enumerate(kinds) if k == "mutate")
        if any(k == "verify" for k in kinds[last_mutate + 1:]):
            out.append(("verified-mutation", "positive",
                        "A test/lint/typecheck ran after the last file change.",
                        "Check for a verify-classified call after the last mutate index."))
        else:
            out.append(("unverified-mutation", "negative",
                        "Files were changed and nothing ran afterwards — correctness rests on "
                        "reading the diff.",
                        "A test/lint/typecheck call after the last mutate index. The Bash "
                        "classifier only recognises commands matched by _BASH_VERIFY."))

    errors = Counter(c.name for c in s.tool_errors)
    looped = {n: c for n, c in errors.items() if c >= ERROR_LOOP_SAME_TOOL}
    if looped:
        detail = ", ".join(f"{n}×{c}" for n, c in sorted(looped.items()))
        out.append(("tool-error-loop", "negative",
                    f"Same tool failed repeatedly ({detail}) — retried instead of changing approach.",
                    "Count is_error results per tool name."))
    elif s.tool_errors:
        out.append(("recovered-from-error", "neutral",
                    f"{len(s.tool_errors)} tool error(s), none repeated on the same tool.",
                    "Same count, grouped by tool name."))

    # Skip the opening prompt: it sets the task and cannot correct work not yet done.
    corrections = [p for p in prompts[1:] if _CORRECTION.search(p)]
    if corrections:
        out.append(("user-correction", "negative",
                    f"{len(corrections)} follow-up prompt(s) read as corrective. First: "
                    f'"{_truncate(corrections[0], 100)}"',
                    "Re-read those prompts; the matcher over-fires on prose using "
                    "\"don't\" or \"stop\" non-correctively."))

    if prompts and len(s.tool_calls) / len(prompts) > CHURN_CALLS_PER_PROMPT:
        out.append(("high-tool-churn", "negative",
                    f"{len(s.tool_calls)} tool calls across {len(prompts)} human prompt(s) "
                    f"(>{CHURN_CALLS_PER_PROMPT}/prompt) — likely exploration that should have "
                    "been a delegated search.",
                    "A legitimately large mechanical task (migration, sweep) produces the same "
                    "ratio; check what the prompts asked for."))

    tail = next((t for t in reversed(s.turns) if t.role == "assistant" and t.text.strip()), None)
    if tail and tail.text.strip().endswith(("?", "？")):
        out.append(("ended-on-question", "neutral",
                    "Session ended with the agent asking a question — work may be unfinished.",
                    "Read the final assistant turn."))

    return out


def suggest_judgement(signals: list[Signal]) -> str:
    """A hint for triage, not a verdict. `judgement` stays null regardless."""
    codes = {c for c, *_ in signals}
    if codes & {"user-correction", "tool-error-loop", "unverified-mutation", "write-before-read"}:
        return "review-first"
    if "conversational" in codes:
        return "n/a"
    return "looks-clean"


# ===========================================================================
# Rendering
# ===========================================================================


def _local_start(s: Session) -> datetime | None:
    # Local timezone of the machine running the script — no hardcoded zone.
    return s.started_at.astimezone() if s.started_at else None


def render(s: Session) -> str:
    signals = derive_signals(s)
    kinds = Counter(c.kind for c in s.tool_calls)
    names = Counter(c.name for c in s.tool_calls)
    prompts = s.user_prompts
    started = _local_start(s)

    lines: list[str] = []
    add = lines.append

    add("---")
    add(f"session_id: {s.session_id}")
    add(f"date: {started.date().isoformat() if started else 'unknown'}")
    add(f"project: {s.project or 'unknown'}")
    add(f"branch: {s.git_branch or 'unknown'}")
    add(f"model: {s.model}")
    add(f"title: {json.dumps(s.ai_title or '(untitled)', ensure_ascii=False)}")
    add(f"human_prompts: {len(prompts)}")
    add(f"tool_calls: {len(s.tool_calls)}")
    add(f"tool_errors: {len(s.tool_errors)}")
    add(f"output_tokens: {s.output_tokens}")
    add(f"duration_min: {s.duration_min if s.duration_min is not None else 'null'}")
    add(f"signals: [{', '.join(sorted(c for c, *_ in signals))}]")
    add(f"suggested_judgement: {suggest_judgement(signals)}")
    add("# --- review fields: null until a reviewer fills them ---")
    add("judgement: null   # success | partial | failure")
    add("agents_md_change: null   # the instruction change this session argues for, or 'none'")
    add("notes: null")
    add("reviewed: false")
    add("---")
    add("")
    add(f"# Session Eval — {s.short_id} · {s.ai_title or 'untitled'}")
    add("")
    add(f"`{s.path}`")
    add("")

    add("## What was asked")
    add("")
    if prompts:
        for i, p in enumerate(prompts, 1):
            flat = " ".join(p.split())
            add(f"{i}. {flat[:PROMPT_EXCERPT_CHARS]}{'…' if len(flat) > PROMPT_EXCERPT_CHARS else ''}")
    else:
        add("_No human prompts recorded._")
    add("")

    add("## Signals")
    add("")
    if signals:
        mark = {"positive": "+", "negative": "−", "neutral": "·"}
        for code, polarity, statement, falsifier in signals:
            add(f"### {mark[polarity]} `{code}`")
            add("")
            add(statement)
            add("")
            add(f"*Falsified by:* {falsifier}")
            add("")
    else:
        add("_No signals fired._")
        add("")

    add("## Tool record")
    add("")
    add("| Bucket | Calls |")
    add("| :--- | ---: |")
    for bucket in ("read", "mutate", "verify", "other"):
        add(f"| {bucket} | {kinds.get(bucket, 0)} |")
    add("")
    if names:
        err = Counter(c.name for c in s.tool_errors)
        add("| Tool | Calls | Errors |")
        add("| :--- | ---: | ---: |")
        for name, count in names.most_common():
            add(f"| `{name}` | {count} | {err.get(name, 0) or ''} |")
        add("")

    if s.tool_errors:
        add("### Failed calls")
        add("")
        for c in s.tool_errors:
            add(f"- turn {c.turn} · `{c.name}` — {c.summary}")
        add("")

    mutations = [c for c in s.tool_calls if c.kind == "mutate"]
    if mutations:
        add("### Mutations, in order")
        add("")
        for c in mutations[:MUTATIONS_SHOWN]:
            add(f"- turn {c.turn} · `{c.name}` — {c.summary}")
        if len(mutations) > MUTATIONS_SHOWN:
            add(f"- _… {len(mutations) - MUTATIONS_SHOWN} more (see transcript)_")
        add("")

    add("## Review")
    add("")
    add("> Fill the frontmatter review fields, then set `reviewed: true`.")
    add("> The question is not \"did the agent do well\" but \"what instruction would have")
    add("> prevented the worst thing in this transcript\".")
    return "\n".join(lines) + "\n"


# ===========================================================================
# Write / merge
# ===========================================================================

_REVIEW_KEYS = ("judgement", "agents_md_change", "notes", "reviewed")


def _existing_review(path: Path) -> dict[str, str]:
    """Already-filled review values from an existing record — the one part of
    the record that cannot be recomputed from the transcript."""
    if not path.is_file():
        return {}
    kept: dict[str, str] = {}
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if i > 0 and line.strip() == "---":
            break
        for key in _REVIEW_KEYS:
            if line.startswith(f"{key}:"):
                value = line.split(":", 1)[1].strip()
                base = value.split("#")[0].strip()
                if base and base not in ("null", "false"):
                    kept[key] = value
    return kept


def write_eval(s: Session, out_dir: Path, force: bool = False) -> tuple[Path, str]:
    started = _local_start(s) or datetime.now().astimezone()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{started.date().isoformat()}_{s.short_id}.md"

    body = render(s)
    kept = {} if force else _existing_review(path)
    status = "regenerated" if path.is_file() else "created"
    if kept:
        for key, value in kept.items():
            body = re.sub(rf"^{key}:.*$", lambda _m, k=key, v=value: f"{k}: {v}", body, count=1, flags=re.M)
        status = "regenerated (review fields preserved)"
    path.write_text(body, encoding="utf-8")
    return path, status


# ===========================================================================
# Optional: corrections-log recurrence
# ===========================================================================
# If the project keeps a log of times the human corrected the agent, this
# measures whether the same class of mistake comes back. Expected format, one
# entry per heading:
#
#     ## 2026-08-03 — short summary
#     **Class:** some-slug
#
# An entry is a *repeat* when an earlier entry already used its class — the
# signal that the previous instruction fix did not hold. HTML comments are
# ignored. Pass a file, or a directory (every *.md in it is read).

_CORR_HEADING = re.compile(r"^## (\d{4}-\d{2}-\d{2}) — (.+)$", re.M)
_CORR_CLASS = re.compile(r"^\*\*Class:\*\*\s*`?([a-z0-9-]+)`?", re.M)
_CORR_COMMENT = re.compile(r"<!--.*?-->", re.S)


def load_correction_entries(source: Path) -> list[tuple[str, str, str | None]]:
    files = sorted(source.glob("*.md")) if source.is_dir() else [source]
    entries: list[tuple[str, str, str | None]] = []
    for f in files:
        if not f.is_file():
            continue
        text = _CORR_COMMENT.sub("", f.read_text(encoding="utf-8"))
        heads = list(_CORR_HEADING.finditer(text))
        for i, h in enumerate(heads):
            body = text[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            m = _CORR_CLASS.search(body)
            entries.append((h.group(1), h.group(2).strip(), m.group(1) if m else None))
    return sorted(entries, key=lambda e: e[0])  # stable: keeps file order within a day


def correction_recurrence(source: Path) -> list[dict]:
    seen: set[str] = set()
    months: dict[str, dict] = {}
    for date, title, cls in load_correction_entries(source):
        row = months.setdefault(date[:7], {"month": date[:7], "logged": 0, "unclassified": 0,
                                           "repeats": 0, "repeat_entries": [], "classes": Counter()})
        row["logged"] += 1
        if cls is None:
            row["unclassified"] += 1
            continue
        row["classes"][cls] += 1
        if cls in seen:
            row["repeats"] += 1
            row["repeat_entries"].append({"date": date, "title": title, "class": cls})
        seen.add(cls)
    result = []
    for month in sorted(months):
        row = months[month]
        classified = row["logged"] - row["unclassified"]
        row["repeat_rate_pct"] = round(100 * row["repeats"] / classified, 1) if classified else None
        row["classes"] = dict(row["classes"].most_common())
        result.append(row)
    return result


def corrections_report(source: Path, as_json: bool = False) -> int:
    if not source.exists():
        print(f"[warn] corrections source not found: {source}")
        return 0
    rows = correction_recurrence(source)
    if as_json:
        print(json.dumps(rows, ensure_ascii=False))
        return 0
    print("[Correction recurrence] repeat = an earlier entry already used this class")
    print("─" * 66)
    print(f"{'month':<9} {'logged':>6} {'repeats':>7} {'rate':>6}  repeat classes")
    for r in rows:
        rate = "—" if r["repeat_rate_pct"] is None else f"{r['repeat_rate_pct']:.0f}%"
        classes = ", ".join(sorted({e["class"] for e in r["repeat_entries"]})) or "—"
        print(f"{r['month']:<9} {r['logged']:>6} {r['repeats']:>7} {rate:>6}  {classes}")
    unclassified = sum(r["unclassified"] for r in rows)
    if unclassified:
        print(f"\n[warn] {unclassified} entry(ies) lack **Class:** — recurrence undercounts")
    return 0


# ===========================================================================
# Rollup
# ===========================================================================

ROLLUP_SCHEMA_VERSION = 1


def compute_rollup(out_dir: Path, month: str, corrections: Path | None = None) -> dict | None:
    """Signal frequencies across one month of records.

    One bad session proves nothing; the same signal firing in most sessions of
    a month is an instruction bug — that is what bug_share_threshold_pct marks.
    """
    files = sorted(out_dir.glob(f"{month}-*.md")) if out_dir.is_dir() else []
    if not files:
        return None

    counts: Counter[str] = Counter()
    unreviewed: list[str] = []
    changes: list[dict] = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        m = re.search(r"^signals: \[(.*)\]$", text, re.M)
        if m and m.group(1).strip():
            counts.update(c.strip() for c in m.group(1).split(","))
        if re.search(r"^reviewed: false$", text, re.M):
            unreviewed.append(f.name)
        cm = re.search(r"^agents_md_change: (.+)$", text, re.M)
        if cm:
            # Strip the template's trailing `# hint` so an unfilled field never
            # reads as a proposed change.
            value = cm.group(1).split("#")[0].strip()
            if value and value not in ("null", "none"):
                changes.append({"file": f.name, "change": value})

    total = len(files)
    data = {
        "rollup_schema_version": ROLLUP_SCHEMA_VERSION,
        "month": month,
        "session_count": total,
        "unreviewed_count": len(unreviewed),
        "unreviewed_files": unreviewed,
        "signals": {code: {"count": n, "share_pct": round(100 * n / total, 1)}
                    for code, n in counts.most_common()},
        "proposed_agents_md_changes": changes,
        "bug_share_threshold_pct": BUG_SHARE_THRESHOLD_PCT,
    }
    if corrections is not None and corrections.exists():
        data["corrections"] = next(
            (r for r in correction_recurrence(corrections) if r["month"] == month), None)
    return data


def rollup(out_dir: Path, month: str, corrections: Path | None, as_json: bool) -> int:
    data = compute_rollup(out_dir, month, corrections)
    if data is None:
        print(f"[warn] no eval records for {month} in {out_dir} — run with --last N first")
        return 0
    path = out_dir / f"rollup-{month}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if as_json:
        print(json.dumps(data, ensure_ascii=False))
        return 0

    total = data["session_count"]
    print(f"[Eval rollup] {month} — {total} session(s)")
    print("─" * 66)
    print(f"{'signal':<24} {'n':>4}  {'share':>6}")
    for code, s in data["signals"].items():
        over = code in NEGATIVE_SIGNALS and s["share_pct"] > BUG_SHARE_THRESHOLD_PCT
        flag = "  <- recurring: candidate instruction fix" if over else ""
        print(f"{code:<24} {s['count']:>4}  {s['share_pct']:>5.0f}%{flag}")
    print("─" * 66)
    print(f"unreviewed: {data['unreviewed_count']}/{total}")
    for name in data["unreviewed_files"][:10]:
        print(f"  · {name}")
    if data["proposed_agents_md_changes"]:
        print("\nproposed instruction changes:")
        for c in data["proposed_agents_md_changes"]:
            print(f"  · {c['file']}: {c['change']}")
    corr = data.get("corrections")
    if corr:
        print(f"\ncorrections logged: {corr['logged']}, repeats: {corr['repeats']}")
    print(f"\n[ok] wrote {_display(path)}")
    return 0


# ===========================================================================
# CLI
# ===========================================================================


def _display(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def cmd_list(cwd: Path) -> int:
    files = list_transcripts(cwd)
    if not files:
        print(f"[warn] no transcripts in {transcript_dir(cwd)}")
        return 0
    print(f"[Transcripts] {len(files)} session(s) in {transcript_dir(cwd)}")
    print("─" * 66)
    for i, f in enumerate(files[:LIST_LIMIT]):
        s = parse_session(f)
        started = _local_start(s)
        when = started.strftime("%Y-%m-%d %H:%M") if started else "?"
        print(f"  recent-{i:<3} {s.short_id}  {when}  "
              f"{len(s.user_prompts):>2}p {len(s.tool_calls):>3}t  {s.ai_title[:34]}")
    if len(files) > LIST_LIMIT:
        print(f"  … {len(files) - LIST_LIMIT} older")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", default="recent", help="path | recent | recent-N | session-id prefix")
    ap.add_argument("--last", type=int, metavar="N", help="eval the N most recent sessions")
    ap.add_argument("--list", action="store_true", help="list transcripts for the project and exit")
    ap.add_argument("--cwd", default=None, help="project directory whose transcripts to read (default: current dir)")
    ap.add_argument("--out", default=None, help=f"directory for eval records (default: <cwd>/{DEFAULT_OUT_DIRNAME})")
    ap.add_argument("--force", action="store_true", help="overwrite filled review fields too")
    ap.add_argument("--rollup", metavar="YYYY-MM", help="monthly signal summary over existing records")
    ap.add_argument("--corrections", metavar="PATH",
                    help="optional corrections log (file or dir); alone prints recurrence, with --rollup adds it")
    ap.add_argument("--json", action="store_true", help="JSON output for --rollup / --corrections")
    args = ap.parse_args(argv)

    cwd = Path(args.cwd).expanduser().resolve() if args.cwd else Path.cwd().resolve()
    out_dir = Path(args.out).expanduser() if args.out else cwd / DEFAULT_OUT_DIRNAME
    corrections = Path(args.corrections).expanduser() if args.corrections else None

    if args.rollup:
        return rollup(out_dir, args.rollup, corrections, args.json)
    if corrections is not None:
        return corrections_report(corrections, as_json=args.json)
    if args.list:
        return cmd_list(cwd)

    if args.last:
        files = list_transcripts(cwd)[: args.last]
        if not files:
            print(f"[warn] no transcripts in {transcript_dir(cwd)}")
            return 0
        for f in files:
            path, status = write_eval(parse_session(f), out_dir, force=args.force)
            print(f"[ok] {status}: {_display(path)}")
        print(f"\n[next] review the records, then: --rollup {datetime.now().strftime('%Y-%m')}")
        return 0

    target = resolve_transcript(cwd, args.session)
    if target is None:
        print(f"[warn] cannot resolve '{args.session}' — run --list to see available sessions")
        return 0
    session = parse_session(target)
    path, status = write_eval(session, out_dir, force=args.force)
    print(f"[ok] {status}: {_display(path)}")
    negatives = [c for c, pol, *_ in derive_signals(session) if pol == "negative"]
    print(f"[warn] negative signals: {', '.join(negatives)}" if negatives else "[ok] no negative signals")
    return 0


if __name__ == "__main__":
    sys.exit(main())
