#!/usr/bin/env python3
"""Check a folder of Markdown notes: parse errors, broken local links, missing heading anchors,
and (with --contract) the frontmatter contract that sharpens search results.

    kb_check.py -d notes/                 # links and parsing only
    kb_check.py -d notes/ --contract      # also require type/status/summary/updated

Contract fields: type (concept|howto|reference|explanation|research|field-note), status
(draft|active|superseded), summary (one line, <= 240 chars), updated (ISO date), optional
review_after (ISO date; warns once passed). A superseded note must link to its replacement.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import sys
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kb_lib import (  # noqa: E402
    add_corpus_args,
    anchor_slug,
    corpus_kwargs,
    corpus_root,
    iter_note_paths,
    load_note,
    local_links,
    markdown_headings,
    parse_date,
    relative,
)

NOTE_TYPES = frozenset({"concept", "howto", "reference", "explanation", "research", "field-note"})
NOTE_STATUSES = frozenset({"draft", "active", "superseded"})


@dataclass(frozen=True)
class Issue:
    path: Path
    severity: str
    code: str
    message: str


def check_note(path: Path, *, contract: bool, today: date) -> list[Issue]:
    try:
        note = load_note(path)
    except Exception as exc:  # OSError, ValueError, and YAML errors when PyYAML is present
        return [Issue(path, "error", "parse_error", str(exc))]

    issues: list[Issue] = []
    meta = note.metadata
    links = local_links(note.body)
    if contract:
        if not note.has_frontmatter:
            return [Issue(path, "error", "missing_frontmatter", "contract mode needs YAML frontmatter")]
        if meta.get("type") not in NOTE_TYPES:
            issues.append(Issue(path, "error", "invalid_type", f"type must be one of {sorted(NOTE_TYPES)}"))
        if meta.get("status") not in NOTE_STATUSES:
            issues.append(Issue(path, "error", "invalid_status", "status must be draft, active, or superseded"))
        summary = meta.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            issues.append(Issue(path, "error", "missing_summary", "summary must be a non-empty sentence"))
        elif "\n" in summary.strip() or len(summary) > 240:
            issues.append(Issue(path, "error", "invalid_summary", "summary must be one line and at most 240 characters"))
        if parse_date(meta.get("updated")) is None:
            issues.append(Issue(path, "error", "invalid_updated", "updated must be an ISO date"))
        if meta.get("review_after") is not None:
            review = parse_date(meta.get("review_after"))
            if review is None:
                issues.append(Issue(path, "error", "invalid_review_after", "review_after must be an ISO date"))
            elif review < today:
                issues.append(Issue(path, "warning", "review_due", "review_after has passed"))
        if meta.get("status") == "superseded" and not links:
            issues.append(Issue(path, "error", "missing_replacement", "superseded notes must link to a replacement"))

    for target, anchor in links:
        resolved = (path.parent / Path(unquote(target))).resolve()
        if not resolved.exists():
            issues.append(Issue(path, "error", "broken_link", f"link target does not exist: {target}"))
            continue
        if anchor and resolved.suffix.lower() == ".md":
            try:
                slugs = {anchor_slug(h) for h in markdown_headings(resolved)}
            except OSError:
                slugs = set()
            if anchor_slug(anchor) not in slugs:
                issues.append(Issue(path, "warning", "missing_anchor", f"heading anchor not found: {target}#{anchor}"))
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_corpus_args(parser)
    parser.add_argument("--contract", action="store_true", help="enforce the frontmatter contract")
    parser.add_argument("--today", type=date.fromisoformat, default=None, help="override today for reproducible review_after checks")
    args = parser.parse_args(argv)
    if not args.directory.is_dir():
        parser.error(f"not a directory: {args.directory}")

    root = corpus_root(args)
    today = args.today or date.today()
    paths = iter_note_paths(args.directory, **corpus_kwargs(args))
    issues = [issue for path in paths for issue in check_note(path, contract=args.contract, today=today)]
    for issue in issues:
        print(f"[{issue.severity.title()}] {relative(issue.path, root)}: {issue.message} ({issue.code})")
    errors = sum(i.severity == "error" for i in issues)
    warnings = len(issues) - errors
    if errors:
        print(f"[Error] {errors} error(s), {warnings} warning(s) in {len(paths)} note(s)")
        return 1
    print(f"[OK] {len(paths)} note(s) checked, {warnings} warning(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
