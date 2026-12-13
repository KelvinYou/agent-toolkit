#!/usr/bin/env python3
"""Mechanical visual-acceptance lint for .pptx decks.

Stdlib only (zipfile + ElementTree): no python-pptx needed. Four rules:

- DECK-ART: the deck has no artwork picture at all, or the cover (slide 1) has none.
- FOCAL: a content slide has neither a text run >= focal_text_ratio x its body
  size nor a picture/chart covering >= focal_visual_min_area of the slide.
- BODY: the slide's main body size (the size carrying the most characters) is
  below body_min_pt.
- RHYTHM: one layout repeats on too many consecutive or total content slides.
  The layout is derived from geometry, e.g. `art-C/text-C` (focal kind + column,
  body-text column), not self-reported.

What it cannot judge: whether artwork is on-topic or well composed.

Thresholds have defaults (DEFAULTS below) and are overridden per project by
`.claude/deck-lint.json`, found by walking up from the project directory:

    {"thresholds": {"body_min_pt": 16}, "disabled_rules": ["DECK-ART"]}

Slides can be exempted from FOCAL/BODY/RHYTHM (and the cover from DECK-ART) by a
sidecar `<deck stem>.deck-lint.json` beside the deck:

    {"exempt": [12], "reason": "appendix inventory"}

An exemption without a non-empty reason is ignored, so it stays reviewable.

Usage: deck_lint.py DECK.pptx [...] [--exempt 4,12] [--layouts] [--config PATH]
Exit code 0 = no findings; 1 = at least one finding; 2 = bad config or unreadable deck.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import sys
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set, Tuple
from xml.etree import ElementTree as ET

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

CONFIG_NAME = "deck-lint.json"
SIDECAR_SUFFIX = ".deck-lint.json"
RULES = ("DECK-ART", "FOCAL", "BODY", "RHYTHM")

# Layout-fingerprint geometry (fractions of slide width/height). These define
# the fingerprint; they are not pass/fail limits.
COLUMN_EDGES = (0.4, 0.6)   # x < 0.4 = L, 0.4..0.6 = C, > 0.6 = R
TITLE_BAND = 0.22           # text centred above this is headline/subtitle
FOOTER_BAND = 0.93          # text centred below this is footer/page number

# name: (default, type, min, max, min_inclusive)
THRESHOLDS = {
    # Largest text on a content slide must be >= this multiple of its body size.
    "focal_text_ratio": (3.0, float, 1.5, 10, True),
    # A picture/chart covering >= this fraction of the slide counts as the focal element.
    "focal_visual_min_area": (0.25, float, 0, 1, False),
    # A picture covering >= this fraction is a background, not focal element or artwork.
    "background_min_area": (0.95, float, 0, 1, False),
    # Main body text (size carrying the most characters) must be at least this.
    "body_min_pt": (18.0, float, 8, 40, True),
    # At most this many consecutive content slides share one layout.
    "rhythm_max_run": (2, int, 1, 10, True),
    # No layout covers more than this fraction of content slides...
    "rhythm_max_share": (0.34, float, 0, 1, False),
    # ...once the deck has at least this many content slides.
    "rhythm_min_content_slides": (6, int, 2, 50, True),
}
DEFAULTS = {k: v[0] for k, v in THRESHOLDS.items()}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    focal_text_ratio: float
    focal_visual_min_area: float
    background_min_area: float
    body_min_pt: float
    rhythm_max_run: int
    rhythm_max_share: float
    rhythm_min_content_slides: int
    disabled_rules: FrozenSet[str] = frozenset()
    enabled: bool = True
    source: Optional[str] = None


def find_config(start: Path) -> Optional[Path]:
    """`.claude/deck-lint.json` in start or its nearest ancestor."""
    start = start.resolve()
    for d in (start, *start.parents):
        candidate = d / ".claude" / CONFIG_NAME
        if candidate.is_file():
            return candidate
    return None


def load_config(path: Optional[Path]) -> Config:
    raw: dict = {}
    if path is not None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"{path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"{path}: top level must be an object")
    unknown = set(raw) - {"thresholds", "disabled_rules", "enabled"}
    if unknown:
        raise ConfigError(f"{path}: unknown key(s) {sorted(unknown)}")
    overrides = raw.get("thresholds") or {}
    if not isinstance(overrides, dict):
        raise ConfigError(f"{path}: `thresholds` must be an object")
    bad = set(overrides) - set(THRESHOLDS)
    if bad:
        raise ConfigError(f"{path}: unknown threshold(s) {sorted(bad)}; known: {sorted(THRESHOLDS)}")
    values = dict(DEFAULTS)
    for name, value in overrides.items():
        _, typ, lo, hi, lo_incl = THRESHOLDS[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or (typ is int and value != int(value)):
            raise ConfigError(f"{path}: `{name}` must be {typ.__name__}")
        value = typ(value)
        if not ((value >= lo if lo_incl else value > lo) and value <= hi):
            raise ConfigError(f"{path}: `{name}`={value} outside {'[' if lo_incl else '('}{lo}, {hi}]")
        values[name] = value
    disabled = raw.get("disabled_rules") or []
    if not isinstance(disabled, list) or set(disabled) - set(RULES):
        raise ConfigError(f"{path}: `disabled_rules` must be a list drawn from {list(RULES)}")
    return Config(**values, disabled_rules=frozenset(disabled),
                  enabled=raw.get("enabled", True) is not False,
                  source=str(path) if path else None)


# --- reading -----------------------------------------------------------------

@dataclass
class Visual:
    kind: str     # "art" (picture or group containing one) | "chart" (graphicFrame)
    area: float   # fraction of slide
    cx: float     # centre x, fraction of slide width


@dataclass
class TextBox:
    chars: int
    max_pt: Optional[float]
    cx: float
    cy: float


@dataclass
class SlideStats:
    number: int
    body_pt: Optional[float] = None
    max_pt: Optional[float] = None
    visuals: List[Visual] = field(default_factory=list)
    texts: List[TextBox] = field(default_factory=list)


@dataclass
class Finding:
    rule: str
    slide: Optional[int]
    message: str
    severity: str = "ERROR"

    def format(self) -> str:
        where = f"slide {self.slide}" if self.slide else "deck"
        return f"{self.severity} [{self.rule}] {where}: {self.message}"


def _column(x: float) -> str:
    return "L" if x < COLUMN_EDGES[0] else "R" if x > COLUMN_EDGES[1] else "C"


def _box(el: ET.Element, w: int, h: int) -> Optional[Tuple[float, float, float]]:
    """First xfrm under el as (centre x, centre y, area) fractions; None if absent."""
    for x in el.iter():
        if x.tag in (A + "xfrm", P + "xfrm"):
            off, ext = x.find(A + "off"), x.find(A + "ext")
            if off is not None and ext is not None and ext.get("cx"):
                ox, oy = int(off.get("x")) / w, int(off.get("y")) / h
                ex, ey = int(ext.get("cx")) / w, int(ext.get("cy")) / h
                return ox + ex / 2, oy + ey / 2, ex * ey
    return None


def _runs(el: ET.Element, default_pt: Optional[float] = None) -> List[Tuple[float, int]]:
    """(point size, non-space chars) per run; runs without sz take the inherited default."""
    out = []
    for run in el.iter(A + "r"):
        rpr, t = run.find(A + "rPr"), run.find(A + "t")
        text = re.sub(r"\s", "", (t.text or "") if t is not None else "")
        if not text:
            continue
        if rpr is not None and rpr.get("sz"):
            out.append((int(rpr.get("sz")) / 100, len(text)))
        elif default_pt:
            out.append((default_pt, len(text)))
    return out


def _rel_target(z: zipfile.ZipFile, part: str, type_suffix: str) -> Optional[str]:
    rels = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
    if rels not in z.namelist():
        return None
    for r in ET.fromstring(z.read(rels)).iter(REL + "Relationship"):
        if r.get("Type", "").endswith(type_suffix):
            return posixpath.normpath(posixpath.join(posixpath.dirname(part), r.get("Target")))
    return None


def _ph(el: ET.Element) -> Optional[Tuple[str, Optional[str]]]:
    """(type, idx) of a placeholder shape; ctrTitle is matched as title."""
    ph = el.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
    if ph is None:
        return None
    kind = ph.get("type", "body")
    return ("title" if kind == "ctrTitle" else kind), ph.get("idx")


class _Inheritance:
    """Placeholder position and default font size from slideLayout, then slideMaster.

    Template decks leave both off the slide's placeholder shapes; PowerPoint
    inherits them, and so must the lint, or body text silently drops out.
    Only lvl1 sizes are resolved; that covers headline and first-level body.
    """

    def __init__(self, z: zipfile.ZipFile, slide_part: str):
        layout = _rel_target(z, slide_part, "/slideLayout")
        master = _rel_target(z, layout, "/slideMaster") if layout else None
        names = set(z.namelist())
        self.chain = [self._index(z, p) for p in (layout, master) if p and p in names]
        self.tx_styles = (ET.fromstring(z.read(master)).find(f"{P}txStyles")
                          if master and master in names else None)

    @staticmethod
    def _index(z: zipfile.ZipFile, part: str) -> dict:
        index: dict = {}
        tree = ET.fromstring(z.read(part)).find(f"{P}cSld/{P}spTree")
        for el in tree if tree is not None else []:
            key = _ph(el)
            if key:
                index.setdefault(("type", key[0]), el)
                if key[1] is not None:
                    index.setdefault(("idx", key[1]), el)
        return index

    def _sources(self, key: Tuple[str, Optional[str]]) -> List[ET.Element]:
        found = []
        for index in self.chain:
            el = index.get(("idx", key[1])) if key[1] is not None else None
            el = el if el is not None else index.get(("type", key[0]))
            if el is not None:
                found.append(el)
        return found

    def resolve(self, el: ET.Element, w: int, h: int):
        """(box, default_pt) for a placeholder shape; (None, None) otherwise."""
        key = _ph(el)
        if key is None:
            return None, None
        sources = self._sources(key)
        box = next((b for b in (_box(s, w, h) for s in sources) if b), None)
        for s in sources:
            d = s.find(f"{P}txBody/{A}lstStyle/{A}lvl1pPr/{A}defRPr")
            if d is not None and d.get("sz"):
                return box, int(d.get("sz")) / 100
        if self.tx_styles is not None:
            style = "titleStyle" if key[0] == "title" else "bodyStyle"
            d = self.tx_styles.find(f"{P}{style}/{A}lvl1pPr/{A}defRPr")
            if d is not None and d.get("sz"):
                return box, int(d.get("sz")) / 100
        return box, None


def _slide_paths(z: zipfile.ZipFile) -> List[str]:
    """Slide part names in presentation order (not zip order)."""
    pres = ET.fromstring(z.read("ppt/presentation.xml"))
    rels = ET.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels.iter(REL + "Relationship")}
    out = []
    for s in pres.iter(P + "sldId"):
        t = target[s.get(R + "id")].lstrip("/")
        out.append("ppt/" + (t[4:] if t.startswith("ppt/") else t))
    return out


def read_deck(path: Path) -> List[SlideStats]:
    with zipfile.ZipFile(path) as z:
        size = ET.fromstring(z.read("ppt/presentation.xml")).find(P + "sldSz")
        w, h = int(size.get("cx")), int(size.get("cy"))
        stats = []
        for n, part in enumerate(_slide_paths(z), 1):
            tree = ET.fromstring(z.read(part)).find(f"{P}cSld/{P}spTree")
            inherit = _Inheritance(z, part)
            s = SlideStats(n)
            chars: Counter = Counter()       # every run: largest size
            body_chars: Counter = Counter()  # excluding footer band: body size
            for el in tree if tree is not None else []:
                tag = el.tag[len(P):] if el.tag.startswith(P) else el.tag
                inherited_box, default_pt = inherit.resolve(el, w, h)
                box = _box(el, w, h) or inherited_box
                if tag == "pic" or (tag == "grpSp" and el.find(f".//{P}pic") is not None):
                    if box:
                        s.visuals.append(Visual("art", box[2], box[0]))
                    continue
                if tag == "graphicFrame":
                    if box:
                        s.visuals.append(Visual("chart", box[2], box[0]))
                    continue
                runs = _runs(el, default_pt)
                in_footer = bool(box) and box[1] > FOOTER_BAND
                for pt, c in runs:
                    chars[pt] += c
                    if not in_footer:
                        body_chars[pt] += c
                if runs and box:
                    s.texts.append(TextBox(sum(c for _, c in runs), max(pt for pt, _ in runs),
                                           box[0], box[1]))
            if chars:
                s.body_pt = (body_chars or chars).most_common(1)[0][0]
                s.max_pt = max(chars)
            stats.append(s)
    return stats


# --- rules -------------------------------------------------------------------

def _artwork(s: SlideStats, cfg: Config) -> List[Visual]:
    return [v for v in s.visuals if v.kind == "art" and v.area < cfg.background_min_area]


def _candidates(s: SlideStats, cfg: Config) -> List[Visual]:
    return _artwork(s, cfg) + [v for v in s.visuals if v.kind == "chart"]


def _focal(s: SlideStats, cfg: Config) -> Optional[Tuple[str, float]]:
    """(kind, centre x) of the dominant element, or None when the slide has none."""
    big = max(_candidates(s, cfg), key=lambda v: v.area, default=None)
    if big and big.area >= cfg.focal_visual_min_area:
        return big.kind, big.cx
    if s.body_pt and s.max_pt and s.max_pt >= cfg.focal_text_ratio * s.body_pt:
        # Position unresolvable even through layout/master inheritance: treat as centred.
        box = next((t for t in s.texts if t.max_pt == s.max_pt), None)
        return "type", box.cx if box else 0.5
    return None


def layout_of(s: SlideStats, cfg: Config) -> str:
    """Derived layout fingerprint: focal kind + column, body-text column."""
    focal = _focal(s, cfg)
    head = f"{focal[0]}-{_column(focal[1])}" if focal else "text"
    body = [t for t in s.texts if TITLE_BAND <= t.cy <= FOOTER_BAND and t.max_pt != s.max_pt]
    total = sum(t.chars for t in body)
    if not total:
        return f"{head}/none"
    return f"{head}/text-{_column(sum(t.cx * t.chars for t in body) / total)}"


def lint_slides(slides: List[SlideStats], cfg: Config,
                exempt: Set[int] = frozenset()) -> List[Finding]:
    findings: List[Finding] = []
    on = lambda rule: rule not in cfg.disabled_rules  # noqa: E731

    if on("DECK-ART"):
        if not any(_artwork(s, cfg) for s in slides):
            findings.append(Finding("DECK-ART", None, "no artwork pictures in the deck"))
        elif slides and not _artwork(slides[0], cfg) and 1 not in exempt:
            findings.append(Finding("DECK-ART", 1, "cover has no artwork picture"))

    if on("BODY"):
        for s in slides:
            if s.number not in exempt and s.body_pt and s.body_pt < cfg.body_min_pt:
                findings.append(Finding(
                    "BODY", s.number,
                    f"main body text {s.body_pt:g} pt is below the {cfg.body_min_pt:g} pt floor; "
                    "shorten or split the slide before shrinking type"))

    if on("FOCAL"):
        for s in slides:
            if s.number in exempt or _focal(s, cfg):
                continue
            visual = max((v.area for v in _candidates(s, cfg)), default=0.0)
            text = (f"largest text {s.max_pt:g} pt = {s.max_pt / s.body_pt:.1f}x body {s.body_pt:g} pt"
                    if s.body_pt else "no sized text")
            findings.append(Finding(
                "FOCAL", s.number,
                f"no dominant element: {text} (need {cfg.focal_text_ratio:g}x), "
                f"largest visual {visual:.0%} of slide (need {cfg.focal_visual_min_area:.0%})"))

    if on("RHYTHM"):
        findings += _rhythm(slides, cfg, exempt)
    return findings


def _rhythm(slides: List[SlideStats], cfg: Config, exempt: Set[int]) -> List[Finding]:
    findings: List[Finding] = []
    content = [(s.number, layout_of(s, cfg)) for s in slides[1:] if s.number not in exempt]

    run: List[int] = []
    prev = None
    for number, layout in content + [(None, None)]:
        if layout == prev and run and number == run[-1] + 1:
            run.append(number)
            continue
        if len(run) > cfg.rhythm_max_run:
            findings.append(Finding("RHYTHM", run[0],
                                    f"slides {run[0]}-{run[-1]} repeat layout `{prev}` "
                                    f"{len(run)} times in a row (max {cfg.rhythm_max_run})"))
        run, prev = ([number], layout) if number else ([], None)

    if len(content) >= cfg.rhythm_min_content_slides:
        counts = Counter(layout for _, layout in content)
        for layout, k in counts.most_common():
            if k / len(content) > cfg.rhythm_max_share:
                where = ", ".join(str(n) for n, lay in content if lay == layout)
                findings.append(Finding("RHYTHM", None,
                                        f"layout `{layout}` on {k} of {len(content)} content slides "
                                        f"({where}); max {cfg.rhythm_max_share:.0%}"))
    return findings


def lint_deck(path: Path, cfg: Config, exempt: Set[int] = frozenset()) -> List[Finding]:
    return lint_slides(read_deck(path), cfg, exempt)


def sidecar_exempt(deck: Path) -> Set[int]:
    """Slides exempted in `<deck stem>.deck-lint.json` beside the deck.

    Shape: {"exempt": [12], "reason": "..."}. Ignored without a non-empty reason.
    """
    sidecar = deck.with_name(deck.stem + SIDECAR_SUFFIX)
    if not sidecar.is_file():
        return set()
    try:
        entry = json.loads(sidecar.read_text(encoding="utf-8"))
        if str(entry.get("reason", "")).strip():
            return {int(n) for n in entry.get("exempt", [])}
    except (OSError, json.JSONDecodeError, AttributeError, TypeError, ValueError):
        pass
    return set()


# --- CLI ---------------------------------------------------------------------

def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="Lint .pptx decks for visual acceptance.")
    ap.add_argument("decks", nargs="+", type=Path)
    ap.add_argument("--exempt", default="",
                    help="comma-separated slide numbers; default: the deck's sidecar exemption")
    ap.add_argument("--layouts", action="store_true",
                    help="print each slide's derived layout fingerprint")
    ap.add_argument("--config", type=Path,
                    help="config file; default: nearest .claude/deck-lint.json")
    args = ap.parse_args(argv)
    override = {int(x) for x in args.exempt.split(",") if x.strip()}

    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    try:
        cfg = load_config(args.config or find_config(project))
    except ConfigError as exc:
        print(f"deck-lint: bad config: {exc}", file=sys.stderr)
        return 2

    errors = 0
    for deck in args.decks:
        try:
            if args.layouts:
                for s in read_deck(deck):
                    print(f"{deck.name} slide {s.number}: {layout_of(s, cfg)}")
            findings = lint_deck(deck, cfg, override or sidecar_exempt(deck))
        except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
            print(f"deck-lint: cannot read {deck}: {exc}", file=sys.stderr)
            return 2
        if not findings:
            print(f"OK {deck.name}: clean")
            continue
        print(f"\n{deck.name}")
        for f in findings:
            print(f"  {f.format()}")
        errors += len(findings)

    if errors:
        print(f"\n{errors} finding(s) across {len(args.decks)} deck(s).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
