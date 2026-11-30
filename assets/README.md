# Approved Hopwise branding (20G.1)

Both new owner-approved originals are retained byte-for-byte. Actual filenames
have one `.png` extension, including the spaces/capitalisation in the icon name.
Neither source is transparent: both are RGB PNGs with opaque light backgrounds.
The banner is standalone artwork, with no mock browser or chat UI to remove.

| Asset | Dimensions | Purpose |
| --- | --- | --- |
| `Hopwise Transit H Icon.png` | 1254 × 1254 | Approved original; favicon fallback |
| `hopwise_banner.png` | 2172 × 724 | Approved original; header fallback |
| `hopwise_favicon_16.png` | 16 × 16 | Small favicon variant retained for inspection/release |
| `hopwise_favicon_32.png` | 32 × 32 | `st.set_page_config(page_icon=...)` |
| `hopwise_header.png` | 2040 × 545 | Primary responsive Streamlit header |

Derivatives were prepared deterministically with Windows' System.Drawing image
library, not generated/redesigned. Runtime needs only the bundled PNG files;
there is no Windows-specific application dependency or external image host.

- Icon: crop `(left=128, top=128, width=1000, height=1000)` to remove excess
  surrounding background, preserving the complete coloured icon. Resize to
  16/32 pixels using high-quality bicubic sampling with reflected edge handling.
- Banner: lossless crop `(left=59, top=76, width=2040, height=545)` retaining
  roughly twenty source pixels around the coloured design. No resampling,
  stretching, recolouring, text replacement or compositing. Header size drops
  from 1,168,293 to 911,512 bytes. Favicon files are 882 and 2,611 bytes.
- Original SHA-256 checksums:
  - Icon: `4e757592fda127dc36cd0823f453a50e58263ea8782feb81bc73017191b6609a`
  - Banner: `014568a389cb408285d6f3a2ad25e92ed4c2e9ca64469cacf4ed1a4a2df8c417`

The previous `hopwise_icon_64.png`, `hopwise_icon_128.png` and
`hopwise_icon_512.png` speech-bubble artwork remains unchanged for history and
is no longer referenced by the passenger interface.

Include all five new branding PNGs and this guide in the eventual release.
They are local repository assets and are not ignored. Nothing is staged here.
Filenames are resolved relative to `streamlit_app.py`, including on Linux.

The single header image scales to the parent width with its original aspect
ratio. There is no duplicate heading/slogan below it and no fixed image height.
If its derivative is missing, the approved original is used. If both are missing,
a plain Hopwise title/slogan keeps the app usable. Missing favicon derivatives
use the original H icon; if that is missing too, Streamlit's default icon is used.

Check the actual browser tab at 16/32 pixels, light/dark themes and narrow screens
before release. The embedded slogan gets smaller on very narrow displays; there
is no art crop or horizontal scroll to enlarge it. Browser favicon caches may
require a hard refresh or a new private window after replacing the icon.
