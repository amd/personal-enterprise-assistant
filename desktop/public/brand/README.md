# Chief of Staff — Priority

The Priority mark uses the two paths from Phosphor's filled `StackSimple`
icon, scaled and colored for Chief of Staff. The top layer uses AMD corporate
gold (`#C1A968`). The SVG files are the editable sources.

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

## Artwork provenance and redistribution

The Priority variants above and their native icon exports use artwork from [Phosphor Icons for React, version
2.1.10](https://www.npmjs.com/package/@phosphor-icons/react/v/2.1.10).
The MIT license permits copying, modification, publication and redistribution.
Include the [copyright and license notice](phosphor_license.txt) when distributing
the artwork, including as standalone icons or in screenshots.

| Previous artwork | Repository origin | Replacement |
| --- | --- | --- |
| `lenovo-laptop.png`, `lenovo-server.png`, `lenovo-cloud.png` | Product images supplied in PR #123 (`491d629`) | Generated laptop, rack and cloud illustrations, respectively |
| `lenovo-agenthub.png` | Agent Hub image added in PR #129 (`e0eaca3`) | Generated mini PC illustration |
| Original three-layer Priority mark and derived icons | Project design adopted in PR #196 (`3bd60be`) | Phosphor `StackSimple` in all three variants and native icons |

The four Worker Endpoints illustrations in `desktop/src/assets/hero/` were
generated together using an AMD-sanctioned AI account. The project owner
confirmed authorization to distribute artwork generated through sanctioned
accounts and approved these four illustrations for release and documentation.

The repository records no redistribution grant for those earlier assets.
In `docs/images/`, the updated `demo-mode-layout-dark.png` shows the endpoint
illustrations and the title-bar mark. Four onboarding screenshots also show
the mark: `onboarding-gateway-dark.png`, `onboarding-gateway-saved-dark.png`,
`onboarding-microsoft-dark.png`, and `onboarding-teams-dark.png`.
