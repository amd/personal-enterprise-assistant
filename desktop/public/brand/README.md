# Chief of Staff — Priority

The app's original identity: three stacked work layers, with the top priority in
AMD corporate gold (`#C1A968`). Simple, flat geometry keeps the mark recognizable
at small sizes. The SVG files are editable source assets; no font is required.

| Asset | Use |
| --- | --- |
| `priority-icon.svg` / `.png` | App icon, favicon and Toolbox cover. Fixed black tile with white/gold mark and a neutral outline, visible on light and dark backgrounds. |
| `priority-on-light.svg` / `.png` | Transparent black/gold mark for light backgrounds. |
| `priority-on-dark.svg` / `.png` | Transparent white/gold mark for dark backgrounds. |

The PNG exports are 1024 × 1024 RGBA. Keep the gold unchanged and preserve the
square view box and surrounding space. Gold is a graphic accent, not small text
on white. Do not stretch, add effects, or use the dark structural mark on a dark
background. Use the universal tile where the host cannot select a theme variant.

## Regenerate

From the repository root, after `npm ci` in `desktop`:

```powershell
./scripts/generate-app-icons.ps1
```

The installed Tauri CLI renders the SVGs and regenerates the tracked native
PNG/ICO/ICNS assets in `desktop/src-tauri/icons`. Extra platform outputs stay in
ignored `.dev-win/brand-icons`. No running app or service is needed.

The title bar uses the universal SVG as a decorative image beside the existing
app name. Pointer events pass through to the existing drag region. The browser
favicon and packaged native icon use the same artwork. Screenshots belong in
the Toolbox media gallery, rather than being reduced to an unreadable thumbnail.
