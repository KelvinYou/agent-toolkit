"""Shared parsing and lexical search for a directory of Markdown notes.

Standard library only. PyYAML is used for frontmatter and YAML query files when it
is installed; without it, frontmatter falls back to a flat ``key: value`` parser
and query files must be JSON.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import fnmatch
import json
from pathlib import Path
import re
from typing import Any

try:  # optional dependency
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - exercised only without PyYAML
    yaml = None

DEFAULT_MIN_TERM_COVERAGE = 0.5
SKIP_DIRS = frozenset({"node_modules", ".git", "archive", "__pycache__"})
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_TOKEN_RE = re.compile(r"[\w-]+", re.UNICODE)
_STOPWORDS = frozenset(
    "a an and are as at be by do does for from how in is it of on or that the their this to what "
    "where which with should can may i me my mine we us our you your".split()
)
_FIELD_WEIGHTS = (("filename", 8), ("title", 8), ("summary", 5), ("headings", 3), ("body", 1))
STATUS_RANK = {"active": 0, "draft": 1, "superseded": 2}


@dataclass(frozen=True)
class Note:
    path: Path
    metadata: dict[str, Any]
    title: str
    summary: str
    headings: tuple[str, ...]
    body: str
    has_frontmatter: bool


@dataclass(frozen=True)
class SearchResult:
    note: Note
    score: int
    matched_fields: tuple[str, ...]


# ---------------------------------------------------------------- discovery

def iter_note_paths(
    directory: Path,
    *,
    recursive: bool = True,
    exclude: tuple[str, ...] = (),
    require_frontmatter: bool = False,
) -> tuple[Path, ...]:
    """Markdown notes under ``directory``.

    Skips hidden and ``_``-prefixed files and folders (generated files such as
    ``_catalog.md`` live there), ``archive/``, ``node_modules/`` and any path
    matching an ``exclude`` glob (matched against the path relative to
    ``directory``).
    """

    directory = directory.resolve()
    candidates = directory.rglob("*.md") if recursive else directory.glob("*.md")
    out = []
    for path in candidates:
        rel = path.relative_to(directory)
        if any(part.startswith((".", "_")) or part in SKIP_DIRS for part in rel.parts):
            continue
        if any(fnmatch.fnmatch(rel.as_posix(), pattern) for pattern in exclude):
            continue
        if require_frontmatter and not _has_frontmatter(path):
            continue
        out.append(path)
    return tuple(sorted(out))


def _has_frontmatter(path: Path) -> bool:
    with path.open(encoding="utf-8") as handle:
        return handle.readline().strip() == "---"


# ---------------------------------------------------------------- parsing

def _parse_simple_frontmatter(text: str) -> dict[str, Any]:
    """Fallback without PyYAML: flat ``key: value`` lines and ``>``/``|`` blocks."""

    data: dict[str, Any] = {}
    key = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if match and not line.startswith((" ", "\t")):
            key, value = match.group(1), match.group(2).strip()
            if value in (">", "|", ">-", "|-", ""):
                data[key] = ""
            else:
                data[key] = value.strip("'\"")
        elif key is not None and line.startswith((" ", "\t")):
            data[key] = (str(data[key]) + " " + line.strip()).strip()
    return data


def split_frontmatter(text: str) -> tuple[dict[str, Any], str, bool]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text, False
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration as exc:
        raise ValueError("unterminated YAML frontmatter") from exc
    raw = "\n".join(lines[1:end])
    if yaml is not None:
        metadata = yaml.safe_load(raw) or {}
    else:
        metadata = _parse_simple_frontmatter(raw)
    if not isinstance(metadata, dict):
        raise ValueError("frontmatter must be a mapping")
    return dict(metadata), "\n".join(lines[end + 1 :]), True


def _first_paragraph(body: str, limit: int = 200) -> str:
    para: list[str] = []
    in_fence = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or stripped.startswith(("#", ">", "|", "<!--", "---")):
            if para:
                break
            continue
        if not stripped:
            if para:
                break
            continue
        para.append(stripped)
    text = " ".join(para)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def load_note(path: Path) -> Note:
    metadata, body, has_fm = split_frontmatter(path.read_text(encoding="utf-8"))
    title = str(metadata.get("title") or "") or path.stem.replace("-", " ").replace("_", " ").title()
    title_from_h1 = not metadata.get("title")
    headings: list[str] = []
    in_fence = False
    for line in body.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        match = None if in_fence else _HEADING_RE.match(line)
        if not match:
            continue
        if len(match.group(1)) == 1 and title_from_h1:
            title, title_from_h1 = match.group(2), False
        else:
            headings.append(match.group(2))
    summary = " ".join(str(metadata.get("summary") or metadata.get("description") or "").split())
    if not summary:
        summary = _first_paragraph(body)
    return Note(path, metadata, title, summary, tuple(headings), body, has_fm)


def load_notes(directory: Path, **kwargs: Any) -> tuple[Note, ...]:
    return tuple(load_note(path) for path in iter_note_paths(directory, **kwargs))


def local_links(body: str) -> tuple[tuple[str, str], ...]:
    """Local Markdown link targets as ``(path, anchor)`` pairs."""

    links = []
    for raw in _LINK_RE.findall(body):
        parts = raw.strip().strip("<>").split()
        if not parts:
            continue
        target = parts[0]
        if target.startswith(("http://", "https://", "mailto:", "#")) or re.match(r"^[a-z][a-z0-9+.-]*:", target):
            continue
        path_part, _, anchor = target.partition("#")
        if path_part:
            links.append((path_part, anchor))
    return tuple(links)


def anchor_slug(value: str) -> str:
    value = re.sub(r"<[^>]+>", "", value).lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    return re.sub(r"[\s-]+", "-", value).strip("-")


def markdown_headings(path: Path) -> tuple[str, ...]:
    return tuple(m.group(2) for line in path.read_text(encoding="utf-8").splitlines() if (m := _HEADING_RE.match(line)))


def parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


# ---------------------------------------------------------------- search

def _canonical_token(token: str) -> str:
    """A deliberately small, dependency-free English normalisation."""

    if token.endswith("ation") and len(token) > 7:
        return token[:-5]
    if token.endswith("ing") and len(token) > 5:
        stem = token[:-3]
        return stem + "e" if stem.endswith("t") else stem
    if token.endswith("es") and len(token) > 4:
        return token[:-2]
    if token.endswith("s") and len(token) > 3:
        return token[:-1]
    return token


def tokens(value: str) -> set[str]:
    return {_canonical_token(t.lower()) for t in _TOKEN_RE.findall(value) if t.lower() not in _STOPWORDS}


def _fields(note: Note) -> dict[str, str]:
    return {
        "filename": note.path.stem.replace("_", " ").replace("-", " "),
        "title": note.title,
        "summary": note.summary,
        "headings": " ".join(note.headings),
        "body": note.body,
    }


def search_notes(
    query: str,
    notes: list[Note] | tuple[Note, ...],
    *,
    limit: int = 3,
    include_superseded: bool = False,
    min_term_coverage: float = DEFAULT_MIN_TERM_COVERAGE,
) -> list[SearchResult]:
    """Deterministic weighted term-overlap ranking.

    Score = sum over fields of (field weight x query terms found in the field).
    A note must contain at least ``min_term_coverage`` of the query terms in any
    field. Ties break on status (active, draft, superseded) then path.
    """

    terms = tokens(query)
    if not terms or limit <= 0:
        return []
    if not 0.0 <= min_term_coverage <= 1.0:
        raise ValueError("min_term_coverage must be between 0 and 1")
    results = []
    for note in notes:
        if not include_superseded and note.metadata.get("status") == "superseded":
            continue
        fields = _fields(note)
        score, matched, matched_terms = 0, [], set()
        for field, weight in _FIELD_WEIGHTS:
            overlap = terms & tokens(fields[field])
            if overlap:
                score += weight * len(overlap)
                matched.append(field)
                matched_terms |= overlap
        if score and len(matched_terms) / len(terms) >= min_term_coverage:
            results.append(SearchResult(note, score, tuple(matched)))
    results.sort(key=lambda r: (-r.score, STATUS_RANK.get(str(r.note.metadata.get("status")), 9), r.note.path.as_posix()))
    return results[:limit]


# ---------------------------------------------------------------- query files

def load_structured(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    if yaml is None:
        raise SystemExit(f"{path}: YAML query files need PyYAML (pip install pyyaml); or use a .json file")
    return yaml.safe_load(text)


# ---------------------------------------------------------------- shared CLI flags

def add_corpus_args(parser: Any) -> None:
    parser.add_argument("--directory", "-d", type=Path, required=True, help="folder of Markdown notes")
    parser.add_argument("--root", type=Path, default=None, help="base for reported and expected paths (default: --directory)")
    parser.add_argument("--top-level", action="store_true", help="only notes directly in --directory (default: walk subfolders)")
    parser.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="skip paths matching GLOB, relative to --directory; repeatable")
    parser.add_argument("--require-frontmatter", action="store_true", help="only index notes that start with YAML frontmatter")


def corpus_kwargs(args: Any) -> dict[str, Any]:
    return {"recursive": not args.top_level, "exclude": tuple(args.exclude), "require_frontmatter": args.require_frontmatter}


def corpus_root(args: Any) -> Path:
    return (args.root or args.directory).resolve()
