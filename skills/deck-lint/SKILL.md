---
name: deck-lint
description: Lint .pptx decks for mechanical visual-acceptance problems before delivering them, covering missing artwork, slides with no dominant element, body text below a size floor, and one layout repeated too often. Use whenever you create, edit or export a PowerPoint deck, before saying a deck is done, when the plugin's deck Stop hook blocks with deck-lint findings, or when the user asks to check, review or lint slides.
allowed-tools: Bash, Read
---

# Deck lint

`scripts/deck_lint.py` reads a `.pptx` directly. It uses only the Python
standard library, so python-pptx is not needed. It reports findings for four
rules:

| Rule | Fails when |
|---|---|
| `DECK-ART` | The deck has no artwork picture, or the cover (slide 1) has none. Pictures covering at least `background_min_area` of the slide count as backgrounds, not artwork. |
| `FOCAL` | A slide has no dominant element. That means no text run at least `focal_text_ratio` times its body size, and no picture or chart covering at least `focal_visual_min_area` of the slide. |
| `BODY` | The slide's main body size (the size carrying the most characters) is below `body_min_pt`. |
| `RHYTHM` | More than `rhythm_max_run` consecutive content slides share one layout. Also fails when one layout covers more than `rhythm_max_share` of content slides, once the deck has at least `rhythm_min_content_slides` content slides. |

The layout is computed from geometry (for example `art-C/text-L`), not
declared by the deck. The lint cannot judge whether artwork is on-topic or well
composed, so look at the rendered slides as well.

## Run it

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/deck-lint/scripts/deck_lint.py" DECK.pptx [...] \
  [--exempt 4,12] [--layouts] [--config PATH]
```

The exit code is 0 when the deck is clean, 1 when there are findings, and 2
when the config is bad or the deck is unreadable. `--layouts` prints each
slide's layout fingerprint, which is useful when fixing `RHYTHM`.

Fix findings by changing the slides. Split or shorten a slide rather than
shrinking its type, and enlarge the headline or the visual so one element
dominates. Do not loosen thresholds to make a deck pass. A deck that still has
findings is a draft; report it that way, with the findings.

## Configure (optional)

Defaults apply when there is no config. To override them per project, create
`.claude/deck-lint.json`. The lint uses the one in the project directory or its
nearest ancestor:

```json
{
  "thresholds": {
    "focal_text_ratio": 3.0,
    "focal_visual_min_area": 0.25,
    "background_min_area": 0.95,
    "body_min_pt": 18,
    "rhythm_max_run": 2,
    "rhythm_max_share": 0.34,
    "rhythm_min_content_slides": 6
  },
  "disabled_rules": [],
  "enabled": true
}
```

The values shown are the defaults. Unknown keys and out-of-range values are
rejected. `"enabled": false` turns off only the Stop hook; the CLI still runs.

To exempt specific slides that were reviewed, such as an appendix inventory,
add a sidecar file named after the deck: `deck.pptx` takes
`deck.deck-lint.json`.

```json
{"exempt": [12], "reason": "appendix inventory, reviewed"}
```

Exempt slides skip `BODY`, `FOCAL` and `RHYTHM`. An exempt slide 1 also skips
the cover check. The lint ignores an exemption that has no `reason`.

## Stop hook

The plugin's `hooks/deck_hook.py` runs this lint on every `.pptx` changed in
the session. It skips decks that git tracks with content unchanged. If there
are findings, it blocks the stop once. See `hooks/README.md`.
