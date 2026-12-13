#!/usr/bin/env python3
"""Claude Code Stop hook: no .pptx is delivered while its deck lint fails.

Reads the Stop-hook JSON on stdin. Cheap gates first, because a plugin hook
fires on every stop in every project:

1. AGENT_TOOLKIT_DECK_HOOK=0, `stop_hook_active`, or no transcript -> exit.
2. The session transcript never mentions ".pptx" -> exit (no tree walk, no git).
3. `.claude/deck-lint.json` with {"enabled": false} -> exit.

Otherwise it walks the project (pruned, time-boxed) for .pptx files modified
since the transcript was created, skips decks git tracks with content unchanged
from HEAD (a clone or checkout refreshes mtimes), and lints the rest with
skills/deck-lint/scripts/deck_lint.py. On findings it returns
{"decision": "block"} once; `stop_hook_active` lets the next stop through, so
the agent must fix the deck or report it as an undelivered draft and the hook
can never loop. Always exits 0.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

PLUGIN_ROOT = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
LINT_SCRIPT = PLUGIN_ROOT / "skills" / "deck-lint" / "scripts" / "deck_lint.py"

PRUNE = {".git", "node_modules", ".next", ".venv", "venv", "__pycache__",
         "dist", "build", "target", ".cache", ".gradle", "Pods"}
WALK_BUDGET_SECONDS = 5.0  # a Stop hook must stay fast in large monorepos
CHUNK = 1 << 20


def session_start(transcript: Optional[str]) -> Optional[float]:
    if not transcript or not Path(transcript).is_file():
        return None
    st = Path(transcript).stat()
    return getattr(st, "st_birthtime", st.st_ctime)


def transcript_mentions_pptx(transcript: str) -> bool:
    """Streaming, case-insensitive search for ".pptx" in the session transcript."""
    needles = (b".pptx", b".PPTX", b".Pptx")
    tail = b""
    try:
        with open(transcript, "rb") as f:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    return False
                buf = tail + chunk
                if any(n in buf for n in needles):
                    return True
                tail = buf[-8:]
    except OSError:
        return False


def project_root(event: dict) -> Optional[Path]:
    project = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd")
    if not project:
        return None
    root = Path(project).resolve()
    # Never walk a whole home directory.
    return None if root == Path.home().resolve() or not root.is_dir() else root


def changed_decks(root: Path, since: float) -> List[Path]:
    out = []
    deadline = time.monotonic() + WALK_BUDGET_SECONDS
    for dirpath, dirnames, filenames in os.walk(root):
        if time.monotonic() > deadline:
            print("deck-hook: walk budget exhausted; some decks were not checked", file=sys.stderr)
            break
        dirnames[:] = [d for d in dirnames if d not in PRUNE]
        for name in filenames:
            if name.lower().endswith(".pptx") and not name.startswith("~$"):
                p = Path(dirpath) / name
                try:
                    if p.stat().st_mtime >= since and not committed_unmodified(p):
                        out.append(p)
                except OSError:
                    continue
    return sorted(out)


def committed_unmodified(p: Path) -> bool:
    """True when git tracks the deck and its content matches HEAD. A clone, checkout
    or restore refreshes mtimes without changing content, so mtime alone misfires."""
    try:
        status = subprocess.run(["git", "-C", str(p.parent), "status", "--porcelain",
                                 "--ignored", "--", p.name],
                                capture_output=True, text=True, timeout=5, check=False)
        if status.returncode != 0 or status.stdout.strip():
            return False
        tracked = subprocess.run(["git", "-C", str(p.parent), "ls-files", "--error-unmatch",
                                  "--", p.name], capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return tracked.returncode == 0


def main() -> int:
    if os.environ.get("AGENT_TOOLKIT_DECK_HOOK") == "0":
        return 0
    try:
        event = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if not isinstance(event, dict) or event.get("stop_hook_active"):
        return 0
    transcript = event.get("transcript_path")
    since = session_start(transcript)
    if since is None or not transcript_mentions_pptx(transcript):
        return 0
    root = project_root(event)
    if root is None:
        return 0

    sys.path.insert(0, str(LINT_SCRIPT.parent))
    try:
        import deck_lint as dl
    except ImportError as exc:
        print(f"deck-hook: deck lint unavailable ({exc}); skipping", file=sys.stderr)
        return 0
    try:
        cfg = dl.load_config(dl.find_config(root))
    except dl.ConfigError as exc:
        print(f"deck-hook: bad config, skipping: {exc}", file=sys.stderr)
        return 0
    if not cfg.enabled:
        return 0

    decks = changed_decks(root, since)
    report = []
    for deck in decks:
        try:
            findings = dl.lint_deck(deck, cfg, dl.sidecar_exempt(deck))
        except Exception as exc:  # a corrupt or half-written deck must not crash the hook
            report.append(f"{deck.relative_to(root)}\n  ERROR [READ] deck: cannot read: {exc}")
            continue
        if findings:
            report.append(str(deck.relative_to(root)))
            report += [f"  {f.format()}" for f in findings]
    if report:
        reason = ("deck-lint failed on .pptx files changed this session:\n" + "\n".join(report)
                  + f"\n\nFix the slides and re-run `python3 \"{LINT_SCRIPT}\" DECK.pptx`. "
                    "If you stop without fixing, report the deck as a draft with these findings, "
                    "not as delivered. Reviewed exceptions (e.g. appendix slides) go in a sidecar "
                    "`<deck stem>.deck-lint.json`: {\"exempt\": [n], \"reason\": \"...\"}.")
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
