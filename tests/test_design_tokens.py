# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The design tokens, checked against the rules they exist to satisfy.

Every number here is *derived from the stylesheet*, never transcribed into it.
That is deliberate: a hand-written contrast table is a stale copy waiting to
happen, and it drifts silently the first time a token changes -- which is the
exact failure mode these assertions exist to catch.

What this covers that a screenshot cannot: a warning colour only renders if the
app is in a warning state, and most of those states need data that does not
exist on a given machine (an overlapping meeting, a pending proposal, an absent
speech model). A capture run verified exactly one of six warning call sites for
that reason. These tests reach all six, because they read the source.

The rules themselves come from two places:

- **WCAG 2.1** -- 4.5:1 for text (1.4.3), 3:1 for non-text UI such as dots,
  bar fills and borders (1.4.11).
- **The AMD brand sheet** -- black and white may be tinted; a brand colour may
  not. The neutral ramp must therefore be built from pure black/white tints,
  and an AMD accent that fails a contrast bar has to be solved by moving the
  *field*, never by darkening the colour.
"""

from __future__ import annotations

import re
from itertools import pairwise
from pathlib import Path

import pytest

# Resolved from this file so the tests read the checkout they live in -- a
# worktree's shared venv has its editable install pinned to the main checkout,
# so an import-based path would silently test the wrong tree.
REPO = Path(__file__).resolve().parents[1]
GLOBAL_CSS = REPO / "desktop" / "src" / "styles" / "global.css"
TONE_TS = REPO / "desktop" / "src" / "lib" / "tone.ts"
SRC = REPO / "desktop" / "src"

TEXT_MIN = 4.5  # WCAG 1.4.3
NON_TEXT_MIN = 3.0  # WCAG 1.4.11


def _luminance(hex_colour: str) -> float:
    """WCAG relative luminance."""
    h = hex_colour.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    srgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _is_prose(line: str) -> bool:
    """Is this line a comment rather than code?

    The scans below read raw lines, so a comment *explaining* why a class was
    removed would otherwise be flagged as a use of it -- which happened the
    first time, to a comment recording why `zinc-600` was too dark. Prose that
    names a class is the normal way these decisions get written down next to
    the code, so it has to stay allowed.
    """
    stripped = line.lstrip()
    return stripped.startswith(("*", "//", "/*", "{/*"))


def contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _tokens() -> tuple[dict[str, str], dict[str, str]]:
    """`(light, dark)` token maps read out of `global.css`.

    `light` is everything declared in `@theme`; `dark` is that map with the
    `:root.dark` block applied over it, which is how the cascade resolves it.
    """
    css = GLOBAL_CSS.read_text(encoding="utf-8")

    dark_block = re.search(r":root\.dark\s*\{(.*?)\}", css, re.S)
    assert dark_block, "no `:root.dark` in global.css -- appearance overrides are load-bearing"

    decl = re.compile(r"(--color-[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,8})\s*;")
    light = {m.group(1): m.group(2) for m in decl.finditer(css[: dark_block.start()])}
    dark = dict(light)
    dark.update({m.group(1): m.group(2) for m in decl.finditer(dark_block.group(1))})

    assert light, "no hex `--color-*` tokens found -- the parser is wrong, not the stylesheet"
    return light, dark


LIGHT, DARK = _tokens()

# The app's own grounds, not an assumed white/black.
LIGHT_BG = LIGHT["--color-zinc-50"]
DARK_BG = DARK.get("--color-surface-reading", DARK["--color-zinc-950"])


def test_dark_reading_is_softened_without_losing_accessibility() -> None:
    """Catch white-on-black glare and unreadable dim text independently."""
    ink = DARK.get("--color-ink-primary", DARK["--color-zinc-50"])
    ratio = contrast(ink, DARK_BG)
    assert 7 <= ratio <= 12, f"dark reading contrast {ratio:.2f}:1 is outside 7..12"


def test_dark_surface_hierarchy_and_text_on_raised_surfaces() -> None:
    """A flat black canvas or dim secondary text must not return."""
    surfaces = [
        DARK[f"--color-surface-{role}"] for role in ("recessed", "reading", "raised", "hover")
    ]
    assert all(_luminance(a) < _luminance(b) for a, b in pairwise(surfaces))
    assert _luminance(surfaces[0]) > _luminance("#181818")
    for surface in surfaces:
        assert contrast(DARK["--color-ink-primary"], surface) >= 7
        assert contrast(DARK["--color-ink-secondary"], surface) >= TEXT_MIN
        assert contrast(DARK["--color-ink-heading"], surface) >= 7
        assert contrast(DARK["--color-accent-ink"], surface) >= TEXT_MIN
        assert contrast(DARK["--color-warn"], surface) >= TEXT_MIN


@pytest.mark.parametrize("tokens", [LIGHT, DARK], ids=["light", "dark"])
def test_onboarding_connection_status_contrast(tokens: dict[str, str]) -> None:
    for state in ("task-done", "disconnected"):
        for surface in ("recessed", "raised"):
            background = tokens[f"--color-surface-{surface}"]
            assert contrast(tokens[f"--color-{state}"], background) >= TEXT_MIN


def test_dark_controls_and_status_marks_remain_distinguishable() -> None:
    """Essential outlines/marks must contrast even on the brightest surface."""
    for role in ("recessed", "reading", "raised", "hover"):
        surface = DARK[f"--color-surface-{role}"]
        for indicator in ("--color-control", "--color-mark", "--color-accent-ink"):
            assert contrast(DARK[indicator], surface) >= NON_TEXT_MIN
    assert _luminance(DARK["--color-separator"]) < _luminance(DARK["--color-control"])


def _dark_utility_colour(classes: str, kind: str, inherited: str, ground: str) -> str:
    """Resolve a literal color utility, including alpha, for contrast checks."""
    matches = list(
        re.finditer(rf"(?:^|\s)(dark:)?{kind}-([a-z][a-z0-9-]*)(?:/(\d+))?(?=\s|$)", classes)
    )
    dark = [m for m in matches if m.group(1)]
    match = (dark or matches)[-1] if matches else None
    if match is None or match.group(2) == "inherit":
        return inherited
    colour = DARK[f"--color-{match.group(2)}"]
    if match.group(3):
        alpha = int(match.group(3)) / 100
        channels = (
            int(colour[i : i + 2], 16) * alpha + int(ground[i : i + 2], 16) * (1 - alpha)
            for i in (1, 3, 5)
        )
        colour = "#" + "".join(f"{round(channel):02x}" for channel in channels)
    return colour


def test_search_matches_remain_readable_on_selected_task_rows() -> None:
    """Gold translucent highlights must not erase secondary text on hover."""
    source = (SRC / "components/ui/Highlight.tsx").read_text(encoding="utf-8")
    mark = re.search(r'<mark[^>]*className="([^"]+)"', source)
    assert mark
    for role in ("recessed", "hover"):
        ground = DARK[f"--color-surface-{role}"]
        fill = _dark_utility_colour(mark[1], "bg", ground, ground)
        for ink_role in ("primary", "secondary"):
            ink = _dark_utility_colour(mark[1], "text", DARK[f"--color-ink-{ink_role}"], fill)
            assert contrast(ink, fill) >= TEXT_MIN


def test_dark_placeholders_are_readable_on_raised_fields() -> None:
    """The browser's 50%-currentColor placeholder fails on charcoal inputs."""
    css = GLOBAL_CSS.read_text(encoding="utf-8")
    rule = re.search(
        r"\.dark\s+input::placeholder\s*,\s*\.dark\s+textarea::placeholder\s*\{([^}]+)\}", css
    )
    assert rule, "dark input/textarea placeholders still use the browser's dim default"
    token = re.search(r"color:\s*var\((--color-[\w-]+)\)", rule[1])
    assert token
    assert contrast(DARK[token[1]], DARK["--color-surface-raised"]) >= TEXT_MIN


def test_skipped_stage_bar_is_visible_against_its_track() -> None:
    """A skipped stage must not be painted the same color as the track."""
    source = (SRC / "components/views/ActivityView.tsx").read_text(encoding="utf-8")
    skipped = re.search(r'skipped:\s*"([^"]+)"', source)
    assert skipped
    ground = DARK["--color-surface-hover"]
    fill = _dark_utility_colour(skipped[1], "bg", ground, ground)
    assert contrast(fill, ground) >= NON_TEXT_MIN


def test_neutral_ramp_is_built_from_black_and_white_only() -> None:
    """Every zinc stop must be a pure grey.

    The brand sheet permits tinting black and white and forbids tinting a brand
    colour, so the neutral ramp has to sit on the grey axis. Tailwind's stock
    zinc is blue-tinted (`zinc-500` is #71717a), which would be a violation at
    every one of the ~470 call sites that use it.
    """
    stops = {k: v for k, v in LIGHT.items() if re.fullmatch(r"--color-zinc-\d+", k)}
    assert stops, "no zinc stops found -- the ramp override has gone missing"

    impure = {}
    for name, value in stops.items():
        h = value.lstrip("#")
        r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
        if not r == g == b:
            impure[name] = value
    assert not impure, f"neutral ramp stops are not pure grey: {impure}"


@pytest.mark.parametrize("appearance", ["light", "dark"])
def test_warn_clears_the_text_bar_in_both_appearances(appearance: str) -> None:
    """Caution has to be legible on its own ground, in both themes.

    This is the token that had to leave the AMD palette: in light mode no AMD
    colour clears 4.5:1 on white (gold 2.30, orange 3.15, teal 2.15) and red
    belongs to Radeon, so there was nothing sanctioned left to use.
    """
    tokens, bg = (LIGHT, LIGHT_BG) if appearance == "light" else (DARK, DARK_BG)
    warn = tokens["--color-warn"]
    ratio = contrast(warn, bg)
    assert ratio >= TEXT_MIN, f"{appearance}: --color-warn {warn} on {bg} is {ratio:.2f}:1"


@pytest.mark.parametrize("appearance", ["light", "dark"])
def test_accent_ink_clears_the_text_bar(appearance: str) -> None:
    """`accent-ink` is the accent resolved per appearance, and it is used as ink.

    Brand gold is 9.14:1 on black but 2.30:1 on white, so light mode resolves
    this to a tint of *black* rather than a darker gold -- tinting black is
    permitted, tinting a brand colour is not.
    """
    tokens, bg = (LIGHT, LIGHT_BG) if appearance == "light" else (DARK, DARK_BG)
    ink = tokens["--color-accent-ink"]
    ratio = contrast(ink, bg)
    assert ratio >= TEXT_MIN, f"{appearance}: --color-accent-ink {ink} on {bg} is {ratio:.2f}:1"


def test_amd_orange_clears_the_non_text_bar_where_it_is_used() -> None:
    """AMD orange marks "runs locally" as a *fill*, never as text.

    3.15:1 on white clears the 3:1 graphical-object floor and fails the 4.5:1
    text floor, which is exactly why `PLACEMENT_FILL` is orange and
    `PLACEMENT_TEXT` is the neutral ink ramp. If this ever fails, the split in
    `tone.ts` has stopped being justified.
    """
    orange = LIGHT["--color-amd-orange"]
    on_light = contrast(orange, LIGHT_BG)
    on_dark = contrast(orange, DARK_BG)
    assert on_light >= NON_TEXT_MIN, f"orange on light is {on_light:.2f}:1"
    assert on_dark >= NON_TEXT_MIN, f"orange on dark is {on_dark:.2f}:1"
    assert on_light < TEXT_MIN, (
        f"orange now clears the text bar on light ({on_light:.2f}:1) -- "
        "the fill/text split in tone.ts was justified by it NOT clearing it"
    )


def test_no_brand_colour_is_used_as_ink_on_a_light_field() -> None:
    """No `text-amd-*` utility anywhere.

    Every AMD accent fails 4.5:1 on white, so a brand colour used as text is
    non-compliant in light mode by construction. Fills are fine and are checked
    above; this guards the ink case.
    """
    offenders = []
    for path in SRC.rglob("*.tsx"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\btext-amd-(gold|orange|teal|red)\b", line):
                offenders.append(f"{path.relative_to(REPO)}:{n}")
    assert not offenders, f"AMD brand colour used as ink: {offenders}"


def test_no_white_text_on_an_accent_fill() -> None:
    """White on gold is 2.30:1 and unreadable; black on gold is 9.14:1.

    Searched as two independent class lookups rather than one ordered regex --
    class order in an attribute is arbitrary, and an ordered pattern silently
    missed `text-white bg-amber-500` when this was first checked by hand.
    """
    offenders = []
    for path in SRC.rglob("*.tsx"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            has_fill = re.search(r"\bbg-(accent|accent-ink|warn)\b", line)
            has_white = re.search(r"\btext-white\b", line)
            if has_fill and has_white:
                offenders.append(f"{path.relative_to(REPO)}:{n}")
    assert not offenders, f"white ink on an accent fill: {offenders}"


def test_every_warning_site_resolves_through_the_tone_token() -> None:
    """The check a screenshot cannot make.

    A warning colour only renders when the app is in that warning state, and
    most of those states need data a given machine does not have -- an
    overlapping meeting, a pending proposal, an absent speech model. A real
    capture run reached one of six warning call sites for exactly that reason.

    So assert it at the source instead: anything rendering a warning uses the
    `warn` token, never a literal hue and never the accent.
    """
    tone = TONE_TS.read_text(encoding="utf-8")
    assert re.search(r"\bwarn:\s*\"text-warn\"", tone), "TONE_TEXT.warn is not `text-warn`"
    assert re.search(r"\bwarn:\s*\"bg-warn\"", tone), "TONE_FILL.warn is not `bg-warn`"

    # Sites that carry warning meaning but render it directly rather than via
    # the TONE_* maps. Each was found bypassing the chokepoint once already.
    direct = {
        "components/AgendaPanel.tsx": "overlapping-meeting glyph",
        "components/ApprovalCard.tsx": "proposal warnings list",
        # Moved out of ChatPanel by #112: the panel is the composer now, and
        # the bubble that carries this warning is a stream entry.
        "components/stream/ChatExchangeEntry.tsx": ("reply may not have used the assigned model"),
        "components/UsageBar.tsx": "fell-through counter",
        "components/views/SettingsView.tsx": "ASR model-state notices",
    }
    missing = []
    for rel, what in direct.items():
        text = (SRC / rel).read_text(encoding="utf-8")
        if "text-warn" not in text and "bg-warn" not in text:
            missing.append(f"{rel} ({what})")
    assert not missing, f"warning sites no longer using the warn token: {missing}"


def test_no_muted_ink_falls_below_aa_on_a_dark_ground() -> None:
    """`dark:text-zinc-400` is 3.94:1 on the dark ground. Nothing may use it.

    This is the regression the restyle shipped and nearly missed: the AMD ramp
    is darker through its middle than Tailwind's, so a slot that used to be a
    readable grey stopped being one at ~79 sites. Light mode improved at the
    same time, and dark is the theme screenshots show at their best, so the
    evidence set concealed it.

    It came back the first time `main` was merged in -- a new view written
    against Tailwind's ramp used the old pairing, and both branches were green
    alone. That is why this is a tree-wide scan rather than a list of files:
    a named-file check cannot see a file that did not exist when it was
    written.
    """
    bad = []
    for stop in ("400", "500", "600"):
        ratio = contrast(DARK[f"--color-zinc-{stop}"], DARK_BG)
        if ratio >= TEXT_MIN:
            continue
        pattern = re.compile(rf"\bdark:text-zinc-{stop}\b")
        for path in SRC.rglob("*.tsx"):
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _is_prose(line):
                    continue
                if pattern.search(line):
                    bad.append(f"{path.relative_to(REPO)}:{n} (zinc-{stop} = {ratio:.2f}:1)")
    assert not bad, f"muted ink below {TEXT_MIN}:1 on dark: {bad}"


def test_no_off_palette_hue_is_used_as_a_utility_class() -> None:
    """Only the tokens and the two flagged exceptions may carry a hue.

    `emerald` and `amber` were the pre-restyle success and caution colours.
    Neither is in the AMD palette, both were replaced by tokens, and both came
    back via a new view on the first merge from `main`. `rose` and `red-600`
    are the two documented conflicts and are allowed; see
    `docs/design_language.md`.

    Matched on `className` content only, so the doc comments that record *why*
    emerald was replaced are not flagged as uses of it.
    """
    banned = re.compile(r"\b(?:bg|text|border|ring|fill|stroke)-(emerald|amber|sky|green|blue)-\d+")
    offenders = []
    for path in SRC.rglob("*.tsx"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "className" not in line and "Record<string, string>" not in line:
                # A bare string in a lookup table still counts; prose does not.
                if not re.search(r'"\s*(?:bg|text)-', line):
                    continue
            m = banned.search(line)
            if m:
                offenders.append(f"{path.relative_to(REPO)}:{n} ({m.group(0)})")
    assert not offenders, f"off-palette hue used as a utility: {offenders}"


# Not only the left rail any more: the name stuck, but what this really covers
# is "a narrow column where someone will reach for 10-11px to fit more in".
# `RightDock.tsx` became one when #109 moved the task list into it -- a side
# pane asked for density is exactly that temptation, and it was 320px wide
# until the first real render showed the list needed 480px to stop truncating
# titles. Widening it does not retire the guard: the pressure is toward fitting
# more rows, not more characters. `views/TasksView.tsx` is
# deliberately NOT here: it already ships text-[10px] in four places, so adding
# it would be a redesign with its own evidence, not a guard.
LEFT_RAIL = (
    "TaskNav.tsx",
    "ModelPanel.tsx",
    "UsageBar.tsx",
    "ui/Select.tsx",
    "RightDock.tsx",
)


def test_left_rail_text_is_at_least_12px() -> None:
    """Users reported the rail's 10-11px text as unreadable; see design_language.md."""
    tiny = re.compile(r"\btext-\[(\d+(?:\.\d+)?)px\]")
    offenders = []
    for name in LEFT_RAIL:
        path = SRC / "components" / name
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _is_prose(line):
                continue
            for m in tiny.finditer(line):
                if float(m.group(1)) < 12:
                    offenders.append(f"{path.relative_to(REPO)}:{n} ({m.group(0)})")
    assert not offenders, f"left-rail text below 12px: {offenders}"


def test_chats_grid_templates_are_literal() -> None:
    """The shell's four column templates must appear as whole class names.

    Collapsed, narrow (360px) or wide (560px, projects in their own column)
    nav beside the 320px calendar; demo mode collapses the nav and widens
    the right pane to 480px for the demo task list.

    Tailwind v4 scans source text for complete class names, so an interpolated
    ``grid-cols-[{width}px_1fr_{right}px]`` emits no CSS -- and the grid still
    renders, as three equal auto columns, which reads as a slightly odd layout
    rather than as a failure. jsdom loads no stylesheet, so no vitest test can
    see this; reading the source is the only check there is.

    Set equality rather than ``in`` checks, so a fifth template cannot sneak
    in beside them.
    """
    app = (SRC / "App.tsx").read_text(encoding="utf-8")
    found = set(re.findall(r"grid-cols-\[[^\]]+\]", app))
    assert found == {
        "grid-cols-[56px_1fr_320px]",
        "grid-cols-[360px_1fr_320px]",
        "grid-cols-[560px_1fr_320px]",
        "grid-cols-[360px_1fr_224px]",
        "grid-cols-[56px_1fr_224px]",
        "grid-cols-[56px_1fr_480px]",
    }, f"shell grid templates are not the four expected literals: {sorted(found)}"


def test_right_dock_width_literals_are_literal() -> None:
    """`RightDock.tsx`'s width must also be a complete class name.

    They have to agree with `App.tsx`'s grid literals above (the third grid
    column's width), but are a second, independent place the same hazard can
    strike: a ``w-[${demo.enabled ? 480 : 320}px]`` template would compile
    (TypeScript has no opinion), render in jsdom (no stylesheet there either),
    and emit no real CSS at all.
    """
    right_dock = (SRC / "components" / "RightDock.tsx").read_text(encoding="utf-8")
    found = set(re.findall(r"w-\[\d+px\]", right_dock))
    assert found == {"w-[224px]", "w-[320px]", "w-[480px]"}, (
        f"RightDock width literals: {sorted(found)}"
    )


def test_hue_separation_between_the_semantic_colours() -> None:
    """Caution, error and "runs locally" must not collide by hue.

    Amber was rejected as the caution colour because it sits ~7 degrees from
    AMD orange -- near enough to read as a tinted brand colour, which the brand
    sheet forbids, and colliding with orange's existing "runs locally" meaning.
    """

    def hue(hex_colour: str) -> float:
        h = hex_colour.lstrip("#")
        r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
        mx, mn = max(r, g, b), min(r, g, b)
        if mx == mn:
            return 0.0
        d = mx - mn
        if mx == r:
            deg = ((g - b) / d) % 6
        elif mx == g:
            deg = (b - r) / d + 2
        else:
            deg = (r - g) / d + 4
        return 60 * deg

    def separation(a: float, b: float) -> float:
        raw = abs(a - b) % 360
        return min(raw, 360 - raw)

    warn_hue = hue(LIGHT["--color-warn"])
    orange_hue = hue(LIGHT["--color-amd-orange"])
    assert separation(warn_hue, orange_hue) >= 45, (
        f"caution ({warn_hue:.0f} deg) is too close to AMD orange ({orange_hue:.0f} deg) -- "
        "it will read as a tinted brand colour and collide with 'runs locally'"
    )


# -- #112 CP4: the three-pane ChatView ---------------------------------------


def _jsx_opening_tags(text: str, data_pane: str) -> list[str]:
    """Every opening-tag source span carrying `data-pane="<data_pane>"`.

    Matched with `[^>]*?` rather than a line-based scan: the attributes this
    test cares about (`data-pane`, `className`) routinely sit on their own
    lines in this codebase's JSX (see `Stream.tsx`'s own `data-pane="stream"`
    element), so a single-line regex would silently match nothing.
    """
    return re.findall(rf'<[^>]*?data-pane="{data_pane}"[^>]*?>', text, re.S)


def _class_names_of(tag: str) -> list[str]:
    """Every class string a tag's `className` can evaluate to.

    A literal yields one. A conditional -- `className={cond ? "a" : "b"}`, which
    is what `ChatView.tsx`'s header became when #121's demo-mode condensed
    variant landed -- yields one per branch, and the caller asserts against all
    of them: a utility that keeps a pane fixed-height has to survive every
    branch, not just whichever the regex happened to find first.

    The earlier `className="([^"]*)"` returned `None` for that tag, and `None`
    is indistinguishable here from "this element has no className at all".
    Scoped to the `className` attribute's own value by brace-matching rather
    than scanning the whole tag, or `data-pane="chrome"` would itself be read
    as a class string.
    """
    m = re.search(r"className=", tag)
    if not m:
        return []
    rest = tag[m.end() :]
    if rest.startswith('"'):
        end = rest.index('"', 1)
        return [rest[1:end]]
    if not rest.startswith("{"):
        return []
    depth = 0
    for i, ch in enumerate(rest):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return re.findall(r'"([^"]*)"', rest[:i])
    return []


def test_the_stream_pane_grows_and_the_chrome_panes_do_not() -> None:
    """Source-level half of the "must not push the composer off screen" rule.

    jsdom performs no layout, so no vitest assertion can see a `data-pane`
    element lose the Tailwind utilities that keep it fixed- or flexible-
    height -- `min-h-0` on a flex child is exactly the class whose absence
    only shows up as a real scrollbar never appearing. Read from source
    instead, same reasoning as `test_chats_grid_templates_are_literal` above.

    The stream pane is checked across both files that could carry it
    (`Stream.tsx` owns the element today; `ChatView.tsx` is where #112 wires
    it in) so a correct implementation passes regardless of which file the
    `data-pane="stream"` attribute physically ends up on.
    """
    chat_view = (SRC / "components" / "views" / "ChatView.tsx").read_text(encoding="utf-8")
    stream = (SRC / "components" / "stream" / "Stream.tsx").read_text(encoding="utf-8")

    stream_tags = _jsx_opening_tags(stream, "stream") + _jsx_opening_tags(chat_view, "stream")
    assert stream_tags, 'no data-pane="stream" element found in Stream.tsx or ChatView.tsx'
    for tag in stream_tags:
        classes = _class_names_of(tag)
        assert classes, f'data-pane="stream" element has no className: {tag!r}'
        for cls in classes:
            assert "flex-1" in cls, f"stream pane missing flex-1: {cls!r}"
            assert "min-h-0" in cls, f"stream pane missing min-h-0: {cls!r}"

    # Two: the day header and the suggestions/error/composer block below.
    #
    # #122 briefly made it three -- a section header above the stream -- and
    # that was withdrawn on use; the separation it stood in for is now drawn
    # on `WorkerEndpoints`' own bottom edge. The bound stays `>=` rather than
    # `==` because this case is about the *invariant* (every chrome pane is
    # `shrink-0`), not about how many panes a given revision happens to have:
    # a future pane should have to satisfy the loop below, not edit this line.
    # A section label remains exactly the kind of thing someone adds without
    # `shrink-0`, after which the stream's `flex-1` eats it.
    chrome_tags = _jsx_opening_tags(chat_view, "chrome")
    assert len(chrome_tags) >= 2, (
        'expected at least two data-pane="chrome" elements in ChatView.tsx, '
        f"found {len(chrome_tags)}"
    )
    for tag in chrome_tags:
        classes = _class_names_of(tag)
        assert classes, f'data-pane="chrome" element has no className: {tag!r}'
        for cls in classes:
            assert "shrink-0" in cls, f"chrome pane missing shrink-0: {cls!r}"


# -- #122: the two section titles, and the room they sit in ------------------

# The chat column carries no background of its own -- `App.tsx` renders
# `<main className="min-h-0 overflow-hidden">` with no `bg-*`, so both headers
# sit on the body's ground (`zinc-50` light / `zinc-950` dark). That is why
# the figures below are measured against LIGHT_BG/DARK_BG and not against some
# panel fill: there is no panel fill.
# One file, not two. #122 added a matching header to `ChatView.tsx` so the
# two could be compared as a relation; it was withdrawn on use, and ChatView
# now declares no <h2> at all. The tint stays here.
SECTION_TITLE_FILES = ("components/hero/WorkerEndpoints.tsx",)


def _literal_h2_classes(text: str) -> list[str]:
    return re.findall(r'<h2\s+className="([^"]*)"', text)


def test_section_titles_use_the_accent_ink_token() -> None:
    """The section header carries the tint, and no stale per-appearance slot.

    `text-zinc-800 dark:text-zinc-100` was a matched-looking slot pair that
    rendered as effectively plain white in dark mode -- legible, but saying
    nothing. The fix is the token, not a hand-picked colour: every AMD accent
    fails 4.5:1 on white, and darkening gold to compensate is the one move the
    brand sheet forbids (`docs/design_language.md`). `--color-accent-ink` is
    the permitted form -- a tint of *black*, resolved per appearance.
    """
    for rel in SECTION_TITLE_FILES:
        classes = _literal_h2_classes((SRC / rel).read_text(encoding="utf-8"))
        assert classes, f"{rel} has no literal-className <h2> section title"
        assert len(set(classes)) == 1, f"{rel} has disagreeing <h2> title classes: {classes}"
        assert "text-accent-ink" in classes[0], (
            f"{rel} section title is not text-accent-ink: {classes[0]!r}"
        )
        assert not re.search(r"\bdark:text-zinc-\d+\b", classes[0]), (
            f"{rel} section title still carries a per-appearance zinc slot "
            f"alongside the token: {classes[0]!r}"
        )


# -- #122: the hero panel's bottom rule, in both appearances -----------------

# The rule separating the hero panel from the stream below it. Its stops are
# deliberately NOT a mirrored pair -- see the component's own comment, and
# `design_language.md`'s "slot symmetry is not contrast symmetry".
HERO_RULE_LIGHT = "#919191"  # zinc-300
HERO_RULE_DARK = DARK["--color-control"]


def test_the_hero_panel_rule_is_visible_in_both_appearances() -> None:
    """A region boundary has to be *seen*, in light and in dark.

    This replaced `border-b border-zinc-100 dark:border-zinc-800`, which
    measured 1.37:1 on the light ground and 1.14:1 on the dark one against a
    3:1 non-text floor -- reported in use as an invisible line. The app's
    35-site house divider (`zinc-200 dark:zinc-700`) sits at 1.98/1.27 and
    would not have fixed it either, which is why this rule is its own pair
    rather than the shared one.

    Each value is checked against ITS OWN ground. Mirroring the slot would put
    `zinc-300` at 6.66:1 on black -- a dark-mode line twice as loud as the
    light-mode one, which is the trap `design_language.md` documents.
    """
    light = contrast(HERO_RULE_LIGHT, LIGHT_BG)
    dark = contrast(HERO_RULE_DARK, DARK_BG)
    assert light >= NON_TEXT_MIN, f"hero rule on light is {light:.2f}:1"
    assert dark >= NON_TEXT_MIN, f"hero rule on dark is {dark:.2f}:1"


def test_the_hero_panel_declares_that_rule_and_declares_it_thick() -> None:
    """The measured stops above are the ones the component actually ships.

    Two pixels, not one: this separates two regions where every other rule in
    the column separates two rows. Asserted at source -- jsdom performs no
    layout, so nothing in vitest can see a border width.
    """
    text = (SRC / "components" / "hero" / "WorkerEndpoints.tsx").read_text(encoding="utf-8")
    section = re.search(r'className="(shrink-0[^"]*border-b[^"]*)"', text)
    assert section, "no bordered shrink-0 section className found in WorkerEndpoints.tsx"
    cls = section.group(1)
    assert "border-b-2" in cls, f"hero rule is not two pixels: {cls!r}"
    assert "border-zinc-300" in cls, f"hero rule light stop changed: {cls!r}"
    assert "dark:border-control" in cls, f"hero rule lacks essential boundary contrast: {cls!r}"


@pytest.mark.parametrize("appearance", ["light", "dark"])
def test_section_title_ink_clears_the_text_bar_on_its_own_ground(appearance: str) -> None:
    """The figure for the ground these titles actually sit on.

    Not a duplicate of `test_accent_ink_clears_the_text_bar`: that one asserts
    the token is usable as ink at all, this one asserts it against the ground
    the *section headers* are rendered on, which is the check
    `design_language.md:97-100` says is the one people skip. Slot symmetry is
    not contrast symmetry -- `text-zinc-700 dark:text-zinc-300` looks like a
    matched pair and measures 12.02:1 against 6.28:1 -- so each appearance is
    measured against its own ground rather than assumed from the other.

    The two grounds are asserted to be the body's, because that is the premise
    the figures rest on: a background added to the chat column later would
    make these numbers describe a field nothing renders on.
    """
    app_tsx = (SRC / "App.tsx").read_text(encoding="utf-8")
    main_tag = re.search(r"<main\s[^>]*>", app_tsx)
    assert main_tag, "no <main> in App.tsx -- the chat column's ground is unknown"
    assert not re.search(r"\bbg-", main_tag.group(0)), (
        "the chat column now carries its own background; the section-title "
        f"contrast figures are measured against the body's ground: {main_tag.group(0)!r}"
    )

    tokens, bg = (LIGHT, LIGHT_BG) if appearance == "light" else (DARK, DARK_BG)
    ink = tokens["--color-accent-ink"]
    ratio = contrast(ink, bg)
    assert ratio >= TEXT_MIN, (
        f"{appearance}: section-title ink {ink} on the column's ground {bg} "
        f"is {ratio:.2f}:1, below {TEXT_MIN}:1"
    )


def test_the_date_row_is_not_padded_back_out() -> None:
    """#122 item 3: the date row gave its vertical room to the stream.

    Source-level, and it has to be: jsdom lays nothing out, so no vitest
    assertion can see a padding utility come back. The bound is on the top
    padding of every branch of the header's conditional className -- `pt-8`
    was the shipped value and the demo branch's `pt-3` was already roughly
    the target weight.

    The heading's `text-2xl` is deliberately NOT bounded here. The two forms
    were never meant to become identical; only the room around the heading
    was taken back.
    """
    chat_view = (SRC / "components" / "views" / "ChatView.tsx").read_text(encoding="utf-8")
    header_tags = [
        tag
        for tag in _jsx_opening_tags(chat_view, "chrome")
        if any("border-b" in cls for cls in _class_names_of(tag))
    ]
    assert header_tags, 'no bordered data-pane="chrome" header found in ChatView.tsx'

    fat = []
    for tag in header_tags:
        for cls in _class_names_of(tag):
            for prop, limit in (("pt", 4), ("pb", 4), ("space-y", 2)):
                for m in re.finditer(rf"\b{prop}-(\d+(?:\.\d+)?)\b", cls):
                    if float(m.group(1)) > limit:
                        fat.append(f"{m.group(0)} (max {prop}-{limit}) in {cls!r}")
    assert not fat, f"the date row has been padded back out: {fat}"


def test_no_class_name_is_assembled_from_a_glued_interpolation() -> None:
    """No `className={{`...`}}` template assembles a class name by interpolation.

    **Narrow by design, not blanket.** Tailwind v4 scans source text for
    COMPLETE class names: ``grid-cols-[${w}px_1fr]`` emits no CSS because the
    interpolation sits glued inside what should be one token, while
    ``ml-1 ${tone}`` -- where `tone` is itself a whole class string, as in
    `lib/tone.ts` -- is safe and is this codebase's established idiom in
    about 25 files. A blanket ``className=\\{`[^`]*\\$\\{`` regex flags both:
    53 matches across 25 files, which is unimplementable as a guard (it would
    forbid the codebase's own established pattern).

    So the rule checked here is narrow: inside a `` className={`...`} ``
    template, a `${...}` is a violation only when it is glued to non-
    whitespace on either side -- i.e. it forms part of a class token rather
    than standing alone as a whole token, with whitespace or the template's
    own start/end as its neighbour. Verified by construction: this rule
    yields zero violations across the tree today, which is what makes it
    usable as a permanent guard rather than a one-time cleanup.
    """
    interpolation = re.compile(r"\$\{[^}]*\}")
    template = re.compile(r"className=\{`([^`]*)`\}", re.S)
    offenders = []
    for path in SRC.rglob("*.tsx"):
        text = path.read_text(encoding="utf-8")
        for tmpl_match in template.finditer(text):
            body = tmpl_match.group(1)
            for interp in interpolation.finditer(body):
                start, end = interp.span()
                before = body[start - 1] if start > 0 else None
                after = body[end] if end < len(body) else None
                glued_before = before is not None and not before.isspace()
                glued_after = after is not None and not after.isspace()
                if glued_before or glued_after:
                    line_no = text.count("\n", 0, tmpl_match.start(1) + start) + 1
                    offenders.append(f"{path.relative_to(REPO)}:{line_no} ({interp.group(0)})")
    assert not offenders, f"class name assembled from a glued interpolation: {offenders}"
