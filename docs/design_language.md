# Design language

Desktop styling and accessibility rules for Personal Enterprise Assistant. The contrast checks in
`tests/test_design_tokens.py` run against the actual design tokens.

## Which guidelines apply

The goal is a good user experience, not conformance to a particular vendor's
document. Two of them are useful and neither is authoritative on its own:

- **Microsoft's Windows app design guidance takes precedence.** This is a
  Windows-only app by hard constraint, not by default — DPAPI, the cp1252
  console, a named Windows mutex, a Windows-shaped title bar. Where a platform
  convention is wanted, it is Windows' convention.
- **Apple's Human Interface Guidelines are consulted for the
  platform-neutral parts only** — information hierarchy, never conveying
  meaning by colour alone, respecting both appearances, restraint in using
  colour at all. The Apple-specific half (SF Pro, Apple layout metrics, Apple
  control idioms) does not apply and should not be cited here.
- **WCAG 2.1 is the one hard floor**: 4.5:1 for text (1.4.3), 3:1 for essential non-text
  indicators such as dots, control outlines and focus rings (1.4.11). Decorative
  separators need not meet that threshold. This is not a preference and
  is enforced by test.

The practical form of "don't convey meaning by colour alone" in this codebase:
every status already carries a glyph or a word, and `UsageBar` renders its
figures as plain ink with the coloured dot as a cross-reference only. That is
the rule being satisfied, not a concession to it.

## The AMD palette, and the one thing about it that surprises people

```
AMD black   #000000     the corporate colour; dark surfaces use permitted grey tints
AMD white   #FFFFFF
AMD gold    #C1A968     the corporate accent
AMD orange  #F26522     Ryzen, Athlon
AMD teal    #00C2DE     EPYC, Instinct, Pensando, commercial
AMD red     #ED1C24     Radeon only
```

**Every AMD accent fails the 4.5:1 text bar on white.** Measured:

```
                on black    on white
AMD gold          9.14:1      2.30:1
AMD orange        6.66:1      3.15:1
AMD teal          9.77:1      2.15:1
```

This is not a defect in the palette — it is *why* the brand mandates
black-dominant layouts (at least 80% of a screen dark, accent at most 20%). But
this app has a real light mode, so the consequence has to be handled rather
than ignored:

- **On a light field, an AMD colour is a graphic, not ink.** Orange at 3.15:1
  clears the 3:1 non-text floor and can be a dot or a bar fill. Gold (2.30) and
  teal (2.15) fail even that on white.
- **A gold *fill* carrying black text is fine in both appearances**, because the
  pairing that matters there is 9.14:1 black-on-gold. Buttons, the chat bubble
  and the unread badge work this way.

### The lever, when an AMD colour is illegible

The brand sheet permits tinting black and white and **forbids tinting a brand
colour**. That asymmetry is the whole toolkit:

- Darkening the gold to make it legible as ink is the obvious fix and is
  exactly the forbidden one. An earlier revision of the restyle did it, to
  `#826D35`; it passed AA and violated the spec it was trying to satisfy.
- The permitted move is to tint *black* instead and let each appearance carry
  its own value. `--color-accent-ink` is the true brand gold in dark mode and
  `#1F1F1F` in light.

Per-appearance values are the intended pattern here, not a workaround.

## The neutral ramp is not Tailwind's

Tailwind's zinc is blue-tinted (`zinc-500` is `#71717a`). The brand requires the
neutral ramp be built from black and white only, so the scale is overridden in
`@theme` with pure greys. ~470 call sites move implicitly; none of them had to
be renamed.

**The trap this creates, and it fails silently:** the AMD ramp is *darker
through its middle* than Tailwind's, so a slot that used to be a readable grey
no longer is. `dark:text-zinc-400` went from 7.76:1 to 3.94:1 — below AA — at
~79 sites, while light mode improved everywhere. Dark is the default theme and
the one screenshots show at their best, so the evidence set actively concealed
it.

The general form, which is the part worth remembering: **slot symmetry is not
contrast symmetry.** `text-zinc-700 dark:text-zinc-300` looks like a matched
pair and measures 12.02:1 against 6.28:1. Check a pair against its own grounds,
never against the mirror-image slot number.

## Dark appearance: comfortable reading and clear boundaries

The dark appearance replaces the literal black ground with permitted achromatic tints. The shared
zinc ramp stays unchanged: light mode and inverse text on gold depend on it.
Use semantic dark utilities instead of assuming that zinc slot numbers describe
surface or text roles:

| Role | Dark value |
| --- | --- |
| `surface-recessed` — title bar, task navigation, calendar dock | #202020 |
| `surface-reading` — main canvas | #282828 |
| `surface-raised` — cards, inputs, menus, dialogs | #303030 |
| `surface-hover` — hover and selected surfaces | #383838 |
| `ink-primary` / `ink-secondary` / `ink-heading` | #D6D6D6 / #B0B0B0 / #E3E3E3 |
| `separator` — decorative rules | #505050 |
| `control` / `mark` — essential outlines and indicators | #888888 |

Primary reading contrast is about 10.14:1 instead of 21:1. Secondary text must
pass 4.5:1 on every supported surface, including hover. Essential control
outlines and status marks must pass 3:1 against adjacent surfaces. Decorative
separators stay quieter; the hero region boundary deliberately uses `control`.
Surfaces in the main pane hierarchy are opaque, so their identities do not
disappear through alpha blending. Gold remains an untinted accent with black
text on gold fills; do not remap inverse text to the reading text color.

These are measured project choices, not universal vendor color prescriptions.
[Microsoft color guidance](https://learn.microsoft.com/en-us/windows/apps/design/signature-experiences/color)
supports lighter prominent surfaces;
[Apple HIG](https://developer.apple.com/design/human-interface-guidelines/dark-mode)
recommends adaptive roles and comfortable legibility. Token tests measure the
actual dark reading, raised, and hovered grounds, not a presumed black canvas.

## Caution leaves the palette, on purpose

Warnings are **violet**, resolved per appearance: `#6D28D9` in light,
`#B39AFA` in dark. The dark value also passes 4.5:1 on hovered charcoal surfaces. This is the one place the app deliberately steps
outside the AMD palette, and the reasoning matters more than the choice:

- In light mode no AMD colour can legally mark warning *text* — the three
  figures above are all under 4.5:1 — and red belongs to Radeon. The palette
  has no answer, so the options were unreadable text, a tinted brand colour, or
  a non-AMD hue. The third is the smallest violation.
- **Amber is the obvious substitute and is wrong twice over.** It sits at hue
  26° against AMD orange's 19°, near enough to read as a tinted brand colour.
  And orange already means "runs locally on Ryzen AI" in this UI, so a second
  orange meaning would collide regardless of brand.
- Violet is ~90° from both the error rose (347°) and AMD orange (19°), and no
  silicon competitor owns purple — green is NVIDIA's, blue is Intel's.

An unconventional caution hue is acceptable *because* the glyph already carries
the meaning. Never-by-colour-alone is satisfied, so the hue's job is
distinctness rather than convention.

## Product colours stay in their product context

`--amd-orange` marks "runs locally" because local inference runs on Ryzen AI
silicon and orange owns Ryzen. That is a product colour inside its own product
context, which is the one case the brand sheet allows.

It is also the better choice on an axis that has nothing to do with brand: the
colour it replaced, `emerald-500`, is near-indistinguishable from the neutral
"cloud" series under deuteranopia. Simulating it (Viénot 1999) and measuring
CIELab ΔE against `zinc-400`:

```
emerald-500   ΔE 24.4
AMD orange    ΔE 70.9
```

## Open conflicts, unresolved

These need a ruling from someone with brand authority, not an engineering
decision:

- **Error red stays `rose-*`.** Red is Radeon's per the brand sheet, but an
  error that does not read as an error is a usability regression. Recolouring
  to gold would collide with caution; using the literal `#ED1C24` outside
  Radeon context would be a worse violation than leaving it.
- **The window Close button stays `red-600`.** OS convention, not brand
  expression — every window on a Windows desktop does this.
- **The monospace face is unspecified by the brand sheet.** Geist Mono is kept;
  substituting an unapproved face would be a guess.
- **The UI face is the OS face, and no sans is bundled.** `--font-sans` is
  `ui-sans-serif, system-ui, "Segoe UI Variable Text", "Segoe UI", sans-serif`,
  so Windows 11 paints Segoe UI Variable Text — the same face as every other
  window on the machine. Klavika is the brand face but is licensed and not
  web-hosted; bundling its stated fallback (Inter) instead made the app read as
  a web page in a frame, which is the opposite of the Windows-conventions rule
  at the top of this document. Naming a brand face the user does not have
  installed is a no-op, so it is not named at all.
- **No AMD logo ships.** It was built and verified rendering correctly at
  75 × 17 px, over the brand's 72 px hard width minimum, then removed: a
  lockup 4.17× as wide as it is tall dominates a 32 px title bar at every
  height that still clears the floor. An Arrowmark-only asset would suit the
  space, but cutting one from the lockup is forbidden ("never reorient, crop,
  or recolor the Arrowmark"), so it would have to come from Amplify as its own
  file.

## Text size

**Floor: 12px (`text-xs`) in the left rail.** Users reported the 10-11px
Jobs and Tokens text as unreadable. The rail was widened 240 -> 264px in
proportion to the 11 -> 12px step so model names keep the room they had, and
the window's `minWidth` rose by the same 24px so the chat column does not pay
for it. Larger sizes are the user's call, via Settings -> Appearance -> Zoom
or Ctrl +/-/0 (a whole-window zoom on top of Windows' own Text size).

The Demo panel preference lives in Settings -> Appearance -> Demo. Its native
checkbox is 24px square, with a clickable On/Off label at least 44px high.

## Onboarding navigation

The connection title, screen count and navigation buttons share one header in
both the overlay and Settings. The controls wrap when space is limited and stay
above the scrolling form. Both hosts show one connection at a time in deployment order.

Lead each account with its status and identity. A green check marks Connected,
a red cross marks Disconnected, and a red exclamation marks Reconnect required.
If a health check cannot reach the service, use a neutral Status unavailable.
Keep the words beside the icons in both themes. Show Connect or Reconnect directly
when needed. Put optional changes and removal under Manage, with a separate
confirmation before removal.

## Stable control positions

Keep controls in place when state changes. Showing or hiding a control, status message or progress indicator must leave other controls in their original positions unless the design explicitly calls for movement. Reserve space for changing content. For a pending action, replace the label with a centered spinner inside the same fixed-size button and preserve its accessible name.

## Disclosure chevrons

**Down when collapsed, up when open** — WinUI's Expander, applied app-wide:
`CaretDown`, adding `rotate-180` when open, with `aria-expanded` on the toggle.
No right-pointing "tree" caret for a fold. A `CaretRight` that does not rotate
means "go somewhere" (e.g. `NextUpCard`), never "expand".

## Where the rules are enforced

`tests/test_design_tokens.py` reads the tokens out of `global.css` and checks
the floors above. It exists because a screenshot cannot: a warning colour only
renders when the app is *in* that state, and most of those states need data a
given machine does not have. A real capture run reached one of six warning call
sites for exactly that reason.

The authoritative comment for any individual decision lives next to the code —
`desktop/src/styles/global.css` for the tokens, `desktop/src/lib/tone.ts` for
the semantic palette. This document is the index, in the same spirit as the
hard-constraints list in `AGENTS.md`.
