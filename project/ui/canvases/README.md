# UI Phase I canvases (mockups)

Copies of the five screen mockups for [UI Phase I](../../ui-ux-spec.md), taken on 29 Nov 2026
from the "WinAd Terminal: Brief and Live" design canvas in Matt's claude.ai account:
<https://claude.ai/artifact/MifJypzhnX1AEYx2XDNsN4> (private). The canvas is the live version;
these files are a snapshot for review and history, kept beside the spec.

| File | Screen |
| --- | --- |
| `Main.dc.html` | 1 Brief |
| `Live.dc.html` | 2 Live (bidders mode and event tail) |
| `Auctions.dc.html` | 3 Auctions (waterfall) |
| `Console.dc.html` | 0 Console |
| `Creatives.dc.html` | 9 Creatives |
| `canvas.json` | Board layout and the design system the canvas uses |
| `ds/medal/` | Medal design system tokens (colors, type, spacing) |

Rendered versions, for viewing without the canvas:

- `png/`: one image per screen (`1 Brief.png`, `2 Live (bidders mode).png`,
  `3 Auctions (waterfall).png`, `0 Console.png`, `9 Creatives.png`).
- `html mocks/WinAd Terminal Brief and Live.html`: a self-contained export of the whole
  canvas; open it in a browser.

All numbers, sessions and findings in them are **sample data**.

The `.dc.html` files are design-canvas components, not standalone pages: each loads `support.js` (the
canvas runtime) and fills `{{...}}` placeholders from the script at the bottom of the file, so
opening one directly in a browser shows the unfilled template. Open the canvas link to see them
rendered. The Inter font files the tokens reference (`ds/medal/fonts/`) are not copied.
