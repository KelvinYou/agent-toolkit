#!/usr/bin/env python3
"""Claude Code Stop hook: "done" means the checks for files changed this session pass.

Opt-in per project via `.claude/verify-hook.json` in the project directory
($CLAUDE_PROJECT_DIR, else the hook event's cwd). Without that file the hook
exits 0 silently before touching git, so it is safe to ship in a plugin that
fires in every project. Format (see hooks/README.md):

    {
      "timeout": 90,
      "checks": [
        {"name": "unit tests", "paths": ["src/**/*.py", "tests/**/*.py"],
         "command": "python3 -m pytest -q", "timeout": 120},
        {"name": "web typecheck", "paths": ["web/**/*.ts", "web/**/*.tsx"],
         "exclude": ["web/node_modules/**"], "command": ["npm", "run", "typecheck"], "cwd": "web"}
      ],
      "guard_tests": ["tests/**/*.py"]
    }

Changed files = uncommitted modified/untracked files whose mtime is at or after
the session transcript's creation, plus every file in commits made since then
(a commit must not skip the gate). Only files this session edited, or named in a
Bash command, are kept, so another session in the same checkout does not trip
this one's gate. A check runs when any changed file matches
one of its `paths` and none of its `exclude` globs. `guard_tests` (optional)
scans lines added to matching files for new skip/only/xfail markers.

On any failure it prints {"decision": "block", "reason": ...} once;
`stop_hook_active` lets the next stop through, so the agent must fix the
failure or report the work as unverified, and the hook can never loop.
Set AGENT_TOOLKIT_VERIFY_HOOK=0 to disable. Always exits 0.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Set, Tuple, Union

CONFIG_REL = Path(".claude") / "verify-hook.json"
DEFAULT_TIMEOUT_SECONDS = 90
OUTPUT_TAIL_LINES = 30

# Anchored at line start so markers quoted inside strings (e.g. fixtures) do not count.
TAMPER = re.compile(
    r"^\s*(?:"
    r"(?:it|test|describe|test\.describe)\.(?:skip|only|todo|fixme)\s*\("  # jest/vitest/playwright
    r"|x(?:it|describe)\s*\("
    r"|@(?:unittest\.)?(?:skip(?:If|Unless)?|expectedFailure)\b"           # unittest
    r"|@pytest\.mark\.(?:skip|skipif|xfail)\b"
    r"|self\.skipTest\s*\("
    r"|t\.Skip(?:Now|f)?\s*\("                                             # go
    r"|#\[ignore\]"                                                         # rust
    r")"
)


@dataclass(frozen=True)
class Check:
    name: str
    include: Tuple["re.Pattern[str]", ...]
    exclude: Tuple["re.Pattern[str]", ...]
    cmd: Union[str, List[str]]
    cwd: Path
    timeout: float

    def wants(self, path: str) -> bool:
        return (any(p.match(path) for p in self.include)
                and not any(p.match(path) for p in self.exclude))

    def display(self) -> str:
        return self.cmd if isinstance(self.cmd, str) else " ".join(self.cmd)


def glob_to_regex(pattern: str) -> "re.Pattern[str]":
    """Project-relative glob: `**` spans directories, `*` and `?` stay within one."""
    out, i = [], 0
    pattern = pattern[2:] if pattern.startswith("./") else pattern
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _strings(value, field_name: str) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return value
    raise ValueError(f"`{field_name}` must be a string or a list of strings")


def load_config(path: Path, project: Path) -> Tuple[List[Check], List["re.Pattern[str]"]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("top level must be an object")
    default_timeout = float(raw.get("timeout", DEFAULT_TIMEOUT_SECONDS))
    checks = []
    for n, entry in enumerate(raw.get("checks") or [], 1):
        if not isinstance(entry, dict):
            raise ValueError(f"checks[{n}] must be an object")
        cmd = entry.get("command")
        if not cmd or not (isinstance(cmd, str) or (isinstance(cmd, list)
                                                    and all(isinstance(c, str) for c in cmd))):
            raise ValueError(f"checks[{n}].command must be a string or a list of strings")
        include = _strings(entry.get("paths"), f"checks[{n}].paths")
        if not include:
            raise ValueError(f"checks[{n}].paths is required")
        checks.append(Check(
            name=str(entry.get("name") or (cmd if isinstance(cmd, str) else " ".join(cmd))),
            include=tuple(glob_to_regex(g) for g in include),
            exclude=tuple(glob_to_regex(g) for g in _strings(entry.get("exclude"),
                                                              f"checks[{n}].exclude")),
            cmd=cmd,
            cwd=(project / entry.get("cwd", ".")).resolve(),
            timeout=float(entry.get("timeout", default_timeout)),
        ))
    guards = [glob_to_regex(g) for g in _strings(raw.get("guard_tests"), "guard_tests")]
    return checks, guards


def session_start(transcript: Optional[str]) -> Optional[float]:
    if not transcript or not Path(transcript).is_file():
        return None
    st = Path(transcript).stat()
    return getattr(st, "st_birthtime", st.st_ctime)


def _git(args: Sequence[str], cwd: Path) -> Tuple[int, str]:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                           timeout=15, check=False)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
              "NotebookEdit": "notebook_path"}


def session_activity(transcript: Optional[str], project: Path) -> Optional[Tuple[Set[str], str]]:
    """(project-relative paths this session's edit tools named, all its Bash commands
    joined), or None when the transcript cannot be read. Edits made by subagents live in
    their own transcripts and are not seen here."""
    if not transcript:
        return None
    try:
        lines = Path(transcript).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    edited, commands = set(), []
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            inputs, name = block.get("input") or {}, block.get("name")
            if name in EDIT_TOOLS and isinstance(inputs.get(EDIT_TOOLS[name]), str):
                try:
                    edited.add(Path(inputs[EDIT_TOOLS[name]]).resolve().relative_to(project).as_posix())
                except ValueError:
                    continue
            elif name == "Bash" and isinstance(inputs.get("command"), str):
                commands.append(inputs["command"])
    return edited, "\n".join(commands)


def changed_files(project: Path, since: float,
                  transcript: Optional[str] = None) -> Tuple[Optional[Path], List[str]]:
    """(git toplevel, project-relative paths touched this session). Missed by design, the
    price of not blaming other sessions: a file changed only by a script this session ran
    without naming it, or named in Bash relative to a `cd`."""
    code, top = _git(["rev-parse", "--show-toplevel"], project)
    if code != 0 or not top.strip():
        return None, []
    top_path = Path(top.strip()).resolve()
    touched = set()
    _, dirty = _git(["ls-files", "-m", "-o", "--exclude-standard"], top_path)
    for rel in dirty.splitlines():
        p = top_path / rel
        try:
            if p.is_file() and p.stat().st_mtime >= since:
                touched.add(p)
        except OSError:
            continue
    _, committed = _git(["log", f"--since=@{int(since)}", "--name-only", "--pretty=format:"],
                        top_path)
    touched.update(top_path / line for line in committed.splitlines()
                   if line and (top_path / line).is_file())
    out = []
    for p in touched:
        try:
            out.append(p.relative_to(project).as_posix())
        except ValueError:
            continue  # outside the project directory
    activity = session_activity(transcript, project)
    if activity is not None:
        edited, commands = activity
        out = [rel for rel in out if rel in edited or rel in commands]
    return top_path, sorted(out)


def added_lines(path: str, project: Path) -> List[str]:
    """Lines added relative to HEAD; an untracked file counts as entirely added."""
    code, _ = _git(["ls-files", "--error-unmatch", "--", path], project)
    if code != 0:
        try:
            return (project / path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
    _, diff = _git(["diff", "HEAD", "--unified=0", "--", path], project)
    return [ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]


def tamper_findings(paths: List[str], guards: List["re.Pattern[str]"], project: Path) -> List[str]:
    findings = []
    for path in paths:
        if not any(g.match(path) for g in guards):
            continue
        for line in added_lines(path, project):
            if TAMPER.search(line):
                findings.append(f"{path}: {line.strip()[:160]}")
    return findings


def run_check(check: Check) -> Optional[str]:
    """None when the check passes, otherwise the tail of its output."""
    try:
        res = subprocess.run(check.cmd, cwd=check.cwd, shell=isinstance(check.cmd, str),
                             capture_output=True, text=True, timeout=check.timeout, check=False)
    except subprocess.TimeoutExpired:
        return f"timed out after {check.timeout:g}s"
    except OSError as exc:
        return f"could not start: {exc}"
    if res.returncode == 0:
        return None
    tail = (res.stdout + res.stderr).strip().splitlines()[-OUTPUT_TAIL_LINES:]
    return "\n".join(tail) or f"exit code {res.returncode}"


def main() -> int:
    if os.environ.get("AGENT_TOOLKIT_VERIFY_HOOK") == "0":
        return 0
    try:
        event = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if not isinstance(event, dict) or event.get("stop_hook_active"):
        return 0
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd")
    if not project_dir:
        return 0
    project = Path(project_dir).resolve()
    config = project / CONFIG_REL
    if not config.is_file():
        return 0  # not opted in: no git, no output
    since = session_start(event.get("transcript_path"))
    if since is None:
        return 0
    try:
        checks, guards = load_config(config, project)
    except (OSError, ValueError, TypeError) as exc:
        print(f"verify-hook: ignoring invalid {CONFIG_REL}: {exc}", file=sys.stderr)
        return 0

    _, paths = changed_files(project, since, event.get("transcript_path"))
    if not paths:
        return 0

    sections = []
    tampered = tamper_findings(paths, guards, project) if guards else []
    if tampered:
        sections.append("Skip/only/xfail markers added to tests changed this session:\n"
                        + "\n".join(f"  {t}" for t in tampered)
                        + "\nRemove them, or tell the user which contract changed and why "
                          "the test no longer applies.")
    for check in checks:
        if not any(check.wants(p) for p in paths):
            continue
        failure = run_check(check)
        if failure:
            where = os.path.relpath(check.cwd, project)
            sections.append(f"{check.name} failed (`{check.display()}` in {where}/):\n{failure}")
    if sections:
        reason = ("Verification gate (.claude/verify-hook.json): files changed this session do not "
                  "pass their checks.\n\n" + "\n\n".join(sections)
                  + "\n\nFix the failures and re-run the command. If a failure predates this "
                    "session, show the evidence and report the work as unverified, not done.")
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
