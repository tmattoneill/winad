# YieldScope browser design

Start with the finding, its impact and the evidence that explains it. Brief summarises
the selected session. Auctions pairs a sortable list with the selected timeline.
Requests opens the evidence drawer. The remaining screens share the same session,
run and query controls. Disabled routes keep their shortcut reservations.

## Visual rules

Use Ink surfaces and Mint for actions and selection. Paper mode uses a darker
Signal derivative for text contrast. Pair red errors, amber warnings and green wins
with words or symbols. Blue marks bids, violet marks server activity and teal marks
GAM. A dashed line marks the timeout. Never equate observed value with revenue.

Use Manrope headings, IBM Plex Sans controls and system monospace for technical
values. Retain 24px rows, 4px spacing increments, thin dividers, a 2px focus
outline and an inset marker on selected rows. Keep wide technical tables scrollable.

## Review

Run `npm run dev` from `ui/` and open `/reference.html` for static synthetic
component samples. The reference page is excluded from the production build.
The sidebar symbol toggles labels. The theme button switches between Ink and
Paper. Preferences use `ys.nav` and `ys.theme`. Narrow windows start collapsed
when there is no saved preference. Resizing to 1350 CSS pixels or narrower
collapses the sidebar, and widening the window expands it again. Once you
toggle the sidebar, your choice takes precedence across resizes and reloads.

Build with `npm run build`. Serve with `uv run winad ui`. Check both themes at
1280x720, 1440x900 and 1920x1080 and at 125% scaling. Open a finding, inspect
an auction and compare the bid, Prebid CPM and GAM bucket with the price tooltip.
Check the Requests drawer and keyboard focus. Keep screenshots of real sessions
private. Fonts and their licences ship under `brand/`.
