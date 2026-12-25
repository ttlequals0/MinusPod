# UI behavior and review contract

Reviewed: 2026-11-25. Applies to desktop, phone, and tablet interfaces.

The HTML guide contains visual examples. Production components own behavior. Change a shared component when a rule applies across screens; do not patch each caller with a different recipe.

## Sources and checks

| Contract | Source | Required check |
| --- | --- | --- |
| Theme values | `frontend/src/index.css`, `frontend/src/themes/themes.ts` | `npm run design:sync`; `npm run design:check`; theme contrast tests |
| Page headers and summary cards | `pageStyles.ts`, Stats `StatCard` | Compare title, action placement, label/value alignment at every supported width |
| Buttons and fields | `buttonStyles.ts`, `fieldStyles.ts`, `rowActionStyles.ts`, `Modal.tsx` footer recipes, global coarse-pointer CSS | Measure the clickable element in a browser |
| Dialogs | `Modal.tsx`, `useDraftClose.tsx` | Name, Tab cycle, Escape ownership, focus restoration, discard flow |
| Page tabs | `PageTabs.tsx` | Arrows, Home/End, selected state, panel relationship |
| Async failures | `QueryError.tsx` and query consumers | Failed requests cannot render an empty-success claim |
| Drafts and updates | `useUnsavedChanges.ts`, `App.tsx`, `main.tsx` | Navigation, unload, pull-to-refresh, explicit update application |
| Browser contracts | `frontend/e2e/ui-contract.spec.ts`, `frontend/e2e/populated-ui.spec.ts` | `npm run test:browser` |

Run these commands from `frontend`. The guide's theme catalog and default tokens are generated from application source. CI fails when the generated values differ. Static HTML examples are illustrations, not substitutes for exercising the React components.

## Responsive layout and targets

- Use at least 44 x 44 CSS px for standalone controls on coarse pointers, including tablets. An icon may be smaller on a fine pointer, and an icon-button visual fills its 44 px target on coarse pointers. Padding outside the clickable element does not enlarge its target. On coarse pointers the global CSS makes the 44px height a hard floor. The 44px width is a base-layer default for buttons, summaries, switches and `touchTarget` elements (links included) that any `min-w-*` utility overrides, so a flex row can give a button its own wider floor. A caller that sets a smaller fine-pointer width scopes it with `pointer-fine:` so the coarse floor survives.
- Inline text links are an exception to the square target rule. Range sliders (`input[type="range"]`, including `ZoomControl`) and custom `[role="slider"]` scrubbers (`WindowScrubber`) carry a 44 px tall hit box on coarse pointers (`pointer-coarse:h-11` or `pointer-coarse:min-h-11`) around their visual track. `Checkbox` overlays its native `<input>` across the full wrapper (`absolute inset-0 h-full w-full opacity-0`) with a built-in 44 px coarse-pointer height floor (and 44 x 44 px when standalone). Combobox and menu popovers (`LanguageCombobox`, `SponsorInput`, `SearchResults`, `SpeedMenu`) render on `bg-card border-border`. Each `[role="option"]` row gets its 44 px coarse-pointer height floor from the global rule in `index.css`, so rows carry no per-row `min-h-11`.
- Preserve action and sorting access when tables become cards. Processing History, Stats episode costs, the Queue list, both Episode review lists, the Patterns table and the Sponsors table use cards below 1280 CSS px. The Patterns and Sponsors cards keep the table's sort fields in a Sort by control. Pattern cards pair an inline `Category` label with a compact `max-w-[11rem]` select. Stats All podcasts and the Episode Processing runs table use cards below 1024 CSS px (`lg`), where their low-priority columns (`lg:table-cell`) are hidden. Downloads uses cards below 768 CSS px (`md`). Patterns, Sponsors, Processing History, Downloads, Stats episode costs, and Stats All podcasts arrange their card fallbacks in a 2-column grid from 600 CSS px (`min-[600px]:grid-cols-2`). Settings All subscriber feeds and Transcript normalization use cards below 640 CSS px (`sm`), and Transcript normalization uses `tableActionBtn` for its row actions so `Edit` and `Delete` fit at `sm` and up. Mobile fallback cards, active processing job cards, and nested `bg-muted/40` settings sub-cards always carry `border border-border`. Every data table builds from the recipe in `tableStyles.ts` (rows below).
- Pattern cards and sponsor cards have a fixed anatomy, so cards in one row of the grid show the same lines at the same height. Each card is a subgrid (`row-span-N grid grid-rows-subgrid`) whose direct children are its lines: 9 for a pattern card, 5 for a sponsor card. Keep `N` equal to that child count; tests enforce it. Row gaps live on the cards (`mb-3`, with `gap-y-0` on the grid), because a subgrid row gap would also pad empty rows. A line is never dropped when its content is missing. A sponsor card shows `-` for no aliases and for no category. A pattern card always renders its state badge row with a `min-h-7` (28 px) reserve, so a card with no state badge is as tall as one with a badge; several badges wrap and grow the row for the whole grid row. The Created and Last matched dates sit one per line below 360 CSS px, so a missing date does not change the card height there. Names and aliases wrap (`break-words`) and are never truncated.
- Card-view sort bars pair a visible `Sort by` label with the field `<select>` and a sort direction button showing an `ArrowUp` or `ArrowDown` icon plus visible direction text (`Ascending`/`Descending`, `Asc`/`Desc`, or `Newest`/`Oldest` for a date sort). The accessible name starts with that text. Never use a bare `ChevronDown`/`ChevronUp` icon on a sort direction button beside a `<select>`.
- Choose table breakpoints from populated content. Check long titles, large counts, IPv4 and IPv6 values, and error messages. Routine lists must fit their containers. Detailed comparison tables may scroll within a named, keyboard-focusable region.
- Keep Since and Until together in a two-column group at 320 CSS px. Each field has a label and reciprocal date limit. Date-only filters must retain their date-only semantics.
- Navigation collapses below 1280 CSS px into a 2-column grid menu (`grid-cols-2`). A last odd item spans both columns, and `Log out` moves from the top header bar into this menu below 1280 CSS px. Keep the active route marked with `aria-current="page"` in all navigation layouts. Below 768 CSS px a fixed bottom tab bar (a `nav` named Primary, layer 40) links `Feeds`, `Patterns`, `Queue`, `History` and `Stats` with 44 px targets and safe-area padding. Those five routes and `Add feed` hide inside the phone hamburger menu (`hidden md:flex`), so the phone menu lists only `Settings` (and `API` in demo mode) plus `Log out`. `--bottom-nav-height` (set at the same `48rem` breakpoint that hides the bar) keeps page content, the Settings save bar and toasts above it. Fixed bars use `above-bottom-nav` and toasts layer at 50. The bar's links derive from `NAV_ITEMS`.
- Verify 320, 390, 466, 626, 768, 890, 1024, 1280, and 1440 CSS px for changed layouts. Include a short viewport when changing dialogs or fixed bars. 466 and 626 (portrait) and 890 (landscape) match a folded and an unfolded foldable phone.
- The Feeds grid has two columns from 600 CSS px; at intermediate two-column widths (`600px` to `767px`), feed cards use compact `64 x 64` px cover art and keep `Delete` icon-only until `md` (`768px`) so the card footer does not crowd. The Feeds toolbar shows the `View` and `Add feed` labels from `600px`. Stat and tile grids use even column counts between 640 and 1023 CSS px. Both the six per-feed episode status tiles and the six Ad review detection counters use a 3x2 grid on phones (`grid-cols-3`).
- The page shell, fixed bars, and floating buttons pad for `env(safe-area-inset-left/right)` through the `.safe-x` and `.safe-x-wide` utilities in `index.css`. The opt-in per-device `data-side-cutout="fill"` root attribute zeroes the side inset only for the page body and bottom tab bar (`.safe-x-fill`); header, status bar, menus, dialogs, toasts and floating buttons always keep it.
- Backgrounds (page, header, bottom bar, Settings save bar, dialog backdrops) bleed to the physical screen edge; text and controls stay inside the safe area. The header pads the top inset itself through `--header-top-pad` when no status bar is showing, and the `theme-color` meta follows the active theme.
- Under `@media (horizontal-viewport-segments: 2)` dialogs stay in the right-hand viewport segment, and popovers anchor to the trigger's viewport segment rather than centering across the hinge.
- Overlapping cut markers on the episode page render as one block card with a segments toggle. Member cards keep their own actions.

## Buttons

There is no `<Button>` component. Recipes are class strings composed at the call site as `${btnBase} ${btnPrimary}`. The base carries size, radius, gap, disabled state, and focus ring, so call sites add only layout classes such as `w-full`.

| Recipe | Use | Notes |
| --- | --- | --- |
| `btnBase` | Size and shape for every standard button (12 px by 6 px padding, 4 px radius) | Always paired with one colour variant |
| `btnLg` | Page-level form actions (Save settings, Add feed, Create feed, dialog primary on wide forms) | Same as `btnBase` with 16 px by 8 px padding |
| `btnPrimary` | The one main action in a card, row, or dialog | One per group |
| `btnSecondary` | Default action beside a primary one | Fill, no border |
| `btnOutline` | Same as secondary | Alias kept for call-site intent |
| `btnGhost` | Low-emphasis action, icon toggles | Muted text, accent hover |
| `btnPrimaryOutline` | Accent action that must not dominate its card: Refresh on feed cards and the feed page, Actions on dashboard and feed-detail episode rows | Primary text and 80 percent primary border, 10 percent primary fill on hover. 40 percent fell below 3:1 on every theme |
| `rowActionsTrigger` | The Actions trigger on dashboard and feed-detail episode rows | `btnSecondary` colours below `sm` (the three-dot icon button), the `btnPrimaryOutline` look from `sm`. Compose it with `btnBase`, never beside `btnSecondary` or `btnPrimaryOutline` |
| `btnDestructive` | The primary action is destructive (confirm delete) | Solid fill |
| `btnSuccess` | The Confirm action beside a primary Play on detection rows and cards | Solid `success` fill, one per group. It keeps Confirm distinct from the primary Play. Text clears 4.5:1 and the fill 3:1 against card and page in every theme |
| `btnDestructiveOutline` | Destructive action beside a primary one (Delete beside Edit) | 80 percent destructive border and 10 percent hover fill, same 3:1 floor |
| `touchTarget` | Standalone button, link or switch that needs a 44 px box | 44 x 44 px on a coarse pointer at every width and on phones; from sm on a fine pointer it has no floor, so its own size applies. Height comes from the global coarse rule and width from the `.touch-target` entry beside the button rule in `index.css`, so no caller adds its own coarse-pointer width |
| `touchCompact` | Icon-only header action beside a heading | 36 px square below sm, text button from sm |
| `touchTargetRow` | Row that must stay on one line on a phone | Full height, shared width below sm |
| `rowActionBtn`, `iconTarget` | Marker and detection row actions and the icon beside them | Icon derives its box from `iconSizes`, the same source as the 28 px row size. 44 px tall on phones, labels never wrap. Cue template rows show Play, Threshold and a More menu that holds the remaining actions with Delete last, and the threshold value is a line of text under the cue's details, not in the button; below 380 px cue template row buttons use tighter padding and Play drops its icon so Play, Threshold and More stay on one line |
| `tableActionBtn` | Detection table rows, Sponsors page actions, Settings Transcript normalization actions, the Patterns page Protect action | 28 px tall on a fine pointer, 44 px on a coarse pointer through the global rule; carries `focusRing`. Detection rows place the status badge, Play, Confirm, Not ad or Keep, Split, Edit and the category select in fixed grid tracks, so each starts at the same x in every row. A control a row hides leaves its slot empty, and a tab without Confirm has no Confirm track. Below lg the title sits on its own line above the controls |
| `cardActionBtn` | Review and detection card actions (Ad review, Detected ads) | 44 px floor; carries `focusRing`. Below sm the actions are 44 px tall icon buttons (`max-sm:h-11 max-sm:w-11 max-sm:grow`) that expand equally to fill the row: Play, Confirm (check), Not ad (X) or Keep (undo arrow), Split, Edit. Each keeps its text label as the accessible name and `title`, hidden visually with `sr-only` (the `hidden sm:inline` approach of the feed Delete button). The category select comes last, after Edit. It fills the space left beside the buttons (`basis-36`, 9rem floor) or wraps to span the full card width below the button row (`max-w-full`), and its text truncates with an ellipsis (its `title` holds the full name). From sm the buttons show text, Not ad and Keep share one width and the select is a fixed `11rem` (`sm:w-44`), so they line up from card to card |
| `dialogFooterBtn` | Dialog footer action | Text label at every width. Derives from `btnBase` as `${btnBase} border border-transparent` |
| `dialogFooterGrid` | Dialog footer with 3 or more actions | Two columns below 360 px, one row of equal columns from 360 to 639 px, flex row from sm |
| `tableLink` | Podcast and episode links inside data tables and their card fallbacks | Lives in `tableStyles`. Foreground text with a muted underline that strengthens on hover; carries `focusRing` |
| `tableCard` | Wrapper around every data table (History, Downloads, Stats, Queue, Episode review) | Card surface, border, 8 px radius, clipped overflow |
| `tableHead` + `th` / `thRight` | Header strip and header cells (`SortHeader` builds from the same type recipe) | Muted fill, 12 px uppercase muted text, `px-4 py-3`; `thRight` for numeric columns |
| `tableBody` + `tableRow` | Body and row of a data table | Divider between rows, muted hover |
| `td` / `tdMuted` / `tdNum` | Body cells | `px-4 py-3` 14 px; muted for secondary data; `tdNum` is muted, right-aligned, tabular |
| `tdEmpty` | The single full-width empty-state cell | Centered muted text, `py-8` |
| `rowCard` | Card fallback for a table row below the table breakpoint | Card surface, border, `p-4` |
| `cardGrid` | Grid of `rowCard`s below the table breakpoint (History, Downloads, Patterns, Sponsors, Stats) | One column, two from 600 px, `gap-3` |
| `subCard` | Muted inset surface inside a page or section card (settings sub-panels, the system health panel) | Lives in `pageStyles`. 8 px radius, border, `bg-muted/40`; add padding at the call site |
| `underToggle` | Help text or sub-controls placed under a switch row | Lives in `fieldStyles`. `sm:ml-14` so the text lines up with the switch label |
| `thBase` (compact tables) | Preview and breakdown tables that keep tighter density (ImportPreviewTable, the Processing runs table) | `py-2` cells, headers built from `thBase` |
| `iconTarget` + `iconVisual` | Icon button with a smaller filled square (AuditionPlayButton, OpenEditorButton) | 44 px hit box on coarse pointers. Visual fills the 44 px target on phones and on coarse pointers at every width; on a fine pointer it is the row size (28 px) from sm up. `iconSizes` has the other sizes (see the button rules). |

- Every button recipe carries `focusRing` and the disabled state through `btnBase` (or `btnLg`). `rowActionBtn`, `cardActionBtn`, and `tableActionBtn` carry `focusRing` too.
- Pair `iconTarget` with `iconVisual`. The focus ring sits on the visual through `group-focus-visible`. `AuditionPlayButton` is the reference and `OpenEditorButton` is the second. A preview play button beside a text button has the same height as that button.
- Icon button sizes come from `iconSizes`, generated from one pixel size per entry, and equal the control beside them: `row` 28 px (beside `rowActionBtn` and `tableActionBtn`), `base` 32 px (beside `btnBase`), `field` 40 px (beside an input or select) and `full` 44 px (beside `cardActionBtn`). On a fine pointer from sm up each keeps its size. On phones and on coarse pointers every size fills the 44 px target.
- An icon-only control centers its icon with inline-flex items-center justify-center or the iconTarget and iconVisual pair. Padding alone places the icon top-left once the coarse-pointer floor stretches the box.
- A group of action buttons stays on one line at every validated width. Count text and captions stay out of the button row. On phones the buttons share the row (`flex-auto` or `flex-1`). If they still do not fit, use a shorter visible label and keep the full accessible name. A wrap or a lone button on a second line is a fault. `expectSingleRow` in `frontend/e2e/fixtures/single-row.ts` enforces it.
- A lone action button in a filter bar (`Add sponsor` on the Sponsors tab) keeps its natural width from `lg` and sits at the end of the bar (`lg:justify-self-end` in a grid). It never stretches to fill a grid column there. Below `lg` it spans the bar at the coarse-pointer height.
- Dialog footers with 3 or more actions keep their text labels at every width. Below 360 CSS px they become two equal columns in two rows, and from 360 to 639 px one row of equal-width columns (dialogFooterGrid), so nothing is icon-only. PatternDetailModal is the reference. A footer with four actions (SplitMarkerModal, or AdReviewModal on a held detection) keeps two columns below sm, since four labels do not fit one row. That grid spans the full dialog content width, and Modal draws the only rule above the footer.
- Inline link-style actions (`text-primary hover:underline`, "Show full match") and selected-state toggles (`PageTabs`, `SegmentedToggle`, pagination numbers) are intentionally not button colour recipes. Section bulk controls (`Expand all` and `Collapse all` in `SectionBulkControls`) use compact `btnSecondary` pill buttons (`text-xs px-2.5 py-1`) with an active search match counter on the left. They are disabled and dimmed with the shared disabled look while a search overrides expansion. On coarse pointers they keep the 44 px minimum height.
- A toolbar `SegmentedToggle` shares the `btnBase` vertical padding and draws its boundary as an inset outline, so the group is exactly 32 px beside buttons on fine pointers and 44 px on coarse ones. The dashboard Feeds/Episodes switch is the reference. In a 44 px filter row or popover (transcript dialog, View menu) pass `tall` so it matches the fields.
- The per-feed segment action selector (five choices with Inherit) passes `fillOnPhone` to `SegmentedToggle`: below `sm` its choices fill the row with `px-1` padding and full text labels, so all five fit at 320 CSS px with no sideways page scroll. The four-choice global selector keeps its normal sizing. The segment action override rows (Known ad patterns, Inserted ads) have five choices globally, which pass `fillOnPhone`, and six with Inherit per feed. Six choices cannot share a 320 CSS px line at a 44 px touch width each, so the per-feed rows pass `gridOnPhone`: below `sm` the choices form a 3 by 2 grid that fills the row.
- Control boundaries (outline button borders, the unchecked checkbox box) stay at or above 3:1 against card and page on every theme: accent borders at 80 percent, the muted checkbox border at 70 percent. `themes.test.tsx` enforces it. Callout and card borders at 40 percent are decorative and exempt.
- Episode rows on the dashboard and the feed detail page use a quiet Actions trigger (the `btnPrimaryOutline` look from `sm`, as on the feed card actions), so no row competes with the content. Each row shows a compact `44 x 44` px artwork thumbnail on phones (`64 x 64` px from `sm`) and combines its dot-separated metadata (`published`, `duration`, `ads detected`) and status badges onto a single wrapping row. Episode titles clamp to two lines on phones (`line-clamp-2 sm:truncate`). Below `sm` the trigger is a neutral secondary three-dot icon button (`btnSecondary` colours, no primary outline) in the card's top-right corner. It is still named `Actions` and is 44 x 44 px on coarse pointers, so the title keeps the rest of the row width. A failed row action shows its `Failed` badge below the trigger on phones, inside the reserved 56 px, and beside it from `sm`. On the dashboard `Episodes` tab, an `Expand all` / `Collapse all` bar sits above the podcast groups, and collapsed group headers surface `held`, `failed`, and `active` counts. Adjacent feed/episode navigation pills (`PrevNextLink`) and the episode page's `Edit ads` and `Add ad` actions keep their visible text labels on phones. The episode page's single `Download` menu lists audio, VTT and chapters, so no separate download buttons sit below the player.
- On the feed detail page, the header places a compact `64 x 64` px cover art thumbnail beside the title on phones (`128 x 128` px from `sm`), arranges its feed actions (`Copy feed URL`, `Refresh feed`, `Delete`) in a 2-column grid below `sm` so full labels and dropdown chevrons fit without clipping (`Copy feed URL` spans both columns when `Refresh feed` is present, so `Refresh feed` and `Delete` share the second row; without an upstream `Copy feed URL` and `Delete` share one row), and keeps those labels visible at all widths. Both the feed detail and episode detail hero cards carry a top-left primary halo, a radial gradient at 16 percent primary fading to transparent over the card surface (`heroCard` in `pageStyles.ts`). The card keeps a softened frame so the halo bleeds through the line, and nothing inside the header has a divider or its own frame. Muted text over the strongest part of the halo stays at 5.37:1 (dark) and 6.32:1 (light). Below the feed detail hero card, `Feed sections` is a `PageTabs` pill bar (`variant="pills"`, the Settings category style at page scale) switching between Episodes (default), Feed settings, Ad distribution and Audio cues; the choice lives in `?section=` and old `#anchor` links still open their section. The episode title search input carries a leading `Search` icon, a `Clear episode search` button, and a `Clear filters` button whenever a status filter or search query is active. Reprocessing several episodes goes through the bulk selection bar. The bulk selection bar is a bordered card: a header with the count and a `Clear selection` link, `Reprocess` and `Pass-through` menus (`DropdownMenu`, two columns on phones) and a `Delete selected` button that is full width below `sm`. The `Per page` selector is a `<select>` in the `Pagination` card header beside the page count, above a rule and the page buttons. Below `sm`, `Pagination` shows the first, current and last page, with an ellipsis only for a gap of two or more pages.
- In the waveform editors (`AdReviewModal`, `CueMarkModal`, `SplitMarkerModal`), the dialog heading is visible on phones in every mode (`headingOnPhone: true`). It wraps to two lines there and truncates to one line from `sm` (`line-clamp-2 sm:line-clamp-1`, full text in `title`, header row `items-start` so the close button stays top-aligned). Boundary `Pin` timestamp pills stay visible on coarse pointers (`pointer-coarse:opacity-100`) as well as on hover and drag. In `AdReviewModal`, the waveform wrapper reserves 20 px above the overlay (`pt-5`) so the pills are not clipped, and a pill near either waveform edge shifts inward (`shiftLabelInward`, also used by the `CueMarkModal` playhead pill). `CueMarkModal` includes a 36 px (`h-9`) top header strip inside its `overflow-hidden` waveform box, and `SplitMarkerModal` reserves `mt-4` above its waveform box and expands its `piece-strip` to `pointer-coarse:min-h-11` on touch devices.

### Media player

`EpisodePlayer` (with `useEpisodePlayer`) is the one episode audio player. Reuse it; do not add a second player or restyle the native `<audio>` element.

- Layout, top to bottom: optional time-saved badge (`timeSaved > 0`), chapter pill bar (only when the episode has chapters), scrubber and timestamps row, transport row.
- Time-saved badge: when `timeSaved > 0`, a centered `tint.success` badge (`data-testid="player-time-saved"`) with a `Scissors` icon reads `<formatElapsed(timeSaved)> of ads removed` (tooltip `Cut from <formatTimestamp(originalDuration)> original audio` when `originalDuration` is known).
- Chapter bar: a bar with no border or fill, so the controls sit on the header surface with `ChevronLeft` and `ChevronRight` ghost buttons around a center chapter trigger button showing the `index/total` pill badge, current chapter title (truncated) and a `ChevronDown` caret. Clicking the center trigger opens a popover list of all chapters with timestamps for one-tap seeking. Previous and next disable at the first and last chapter.
- Scrubber: a custom themed pill track (`h-2 rounded-full bg-secondary`) with a `bg-primary` fill bar, a tick (`h-3 w-0.5`) at each chapter start after 0, and a `16 x 16` px circular playhead thumb (`bg-primary ring-2 ring-card`), overlaid with a full-height (`44` px) `opacity-0` native `<input type="range">` (`peer`) whose `:focus-visible` ring paints on the visual track. Elapsed time sits left and remaining time right as `-m:ss` (`formatTimestamp`), flanking the scrubber inline from `18rem` of container width and dropping to a row below the scrubber on narrower containers.
- Transport: back 15 seconds, play or pause (with filled `fill-current` icon), forward 30 seconds. Center this group independently of mute and speed. Below 336 CSS px (`21rem`) of container content width, put mute and speed together on a second centered row. At wider sizes, place mute at the left edge and speed at the right edge. Keep the Gauge icon visible at every width.
- The ad editor and cue editor transport bar (`TransportBar`) follows the same second-row rule below sm: it sits inside the dialog body padding, and under 336 CSS px of bar content width the speed trigger moves to a second centered row.
- Icons: `RotateCcw` and `RotateCw` at 32 px with the seconds number centered inside the circle, `Play` and `Pause` at 24 px (`fill-current`), chapter chevrons at 20 px, mute `Volume2` / `VolumeX` and speed `Gauge` at 16 px.

| Control | Recipe | Size |
| --- | --- | --- |
| Play and pause | `${btnBase} ${btnPrimary}` as a filled circle (`rounded-full shadow-sm`) | 56 px at every width |
| Back and forward | `${btnBase} ${btnGhost} ${touchTarget}` with `h-11 w-11 shrink-0 px-0` | 44 x 44 CSS px at every width |
| Mute, speed, chapter trigger and chapter chevrons | `${btnBase} ${btnGhost} ${touchTarget}` | 44 px on coarse pointers, 32 px tall on desktop with a fine pointer |
| Container | `@container rounded-xl` (no border, fill or shadow, so the player sits on the header surface) with `focusRing`, `tabIndex={0}`, `role="group"` | `p-3`, `p-4` from sm |
| Seek range | 44 px tall hit box (`opacity-0 peer` over `h-2` pill track), `focusRing` | Full width |

- Previous chapter restarts the current chapter when the playhead is more than 3 s into it; otherwise it goes to the previous chapter.
- Speed cycles 1x, 1.25x, 1.5x, 1.75x, 2x, 0.8x and wraps. The choice persists under the `minuspod.playbackRate` localStorage key and applies to every episode.
- With focus on the player container, Space toggles play and Left and Right skip back 15 and forward 30 seconds. Ignore controls, editable content, repeated keys, composition, modifiers, and handled events.
- The scrubber seeks on release. The time row and chapter title follow the drag; commit on pointer up, key up, or blur. Pointer cancellation discards the preview.
- Disable seek, skip, and chapter navigation until duration is known. Use "-" for unknown remaining time. Reset the timeline when the media source empties.
- Announce buffering as "Loading audio...". Failed media shows "Could not play this audio." and Retry playback. Chapter failures have their own Retry chapters action without restarting audio.
- Check every speed at narrow widths, especially 1.75x. Measure control bounds against the player, not just the document width. The play button stays on the container's center line.
- The episode description sits under the player in `ExpandableText` with `toggleText` "Show more" and "Show less". The control appears only when the text overflows.
- Focusing a link inside collapsed rich text expands it and scrolls the link into view. Keyboard focus must never remain on clipped content.

### Shared field, badge, and component recipes

- Fields: `inputBase`, `selectBase`, and `textareaBase` share one chrome (4 px radius, `bg-background`, `border-input`, `text-foreground`) and inputs and selects share one explicit height (40 px, 44 px on coarse pointers) set in `index.css`, with `appearance: none` on selects (chevron drawn in CSS as two stroked diagonals in `--muted-foreground`, so it matches the app's other chevrons in every theme) and time inputs so WebKit cannot size them differently. The height sits in the base layer, so an input that is deliberately compact or taller takes `h-auto` (a bare icon search field, a read-only URL box) and the unlayered 44 px `min-height` still floors it on coarse pointers. A time input is compact (8 rem at most) and never wider than its cell. Textareas size by rows. `labelBase` is the form label; `filterLabel` stays the muted label in filter rows.
- Badges: `badgeBase` is the one badge shape (12 px, medium weight, no wrap) and takes a `tint`. `Badge` is `badgeBase` with `max-w-full` and its text in a truncating span, so long text ends in an ellipsis and the `title` carries the full text; pass `wrap` to let a name wrap instead. Use it for any badge that carries a name or other long text, and do not add `max-w-full` or `truncate` at the call site. `RemovableChip` is the one exception: it wraps its label on purpose. `countPill` is the round count pill and also takes a tint.
- A table cell that pairs text with a badge (the Category column of the Sponsors table) puts both in one `flex items-center gap-2 min-w-0` row. The text takes the remaining width (`min-w-0 flex-1 break-words`) and wraps when it is long; it is never truncated. The badge follows it, so every badge in the column ends at the same right edge whatever the text length. A cell with a badge and no text shows `-` in the text slot, which keeps the badge on that edge.
- `StatusBadge` renders an episode status with its shared color and label. Use it instead of composing `badgeBase` with `displayStatusColor` by hand. `short` drops qualifiers such as "permanently" and "(offline)".
- `AudioRemovedBadge` is a `Badge` with `tone="pink"`, a tint no episode status or sibling chip in a row or header uses. It follows the status badge when the API reports `audioRemoved` and no run is queued or processing (`showAudioRemoved`). The episode page states the reason in a muted `role="note"` line where the player would be.
- `StatTile` is the metric card: label above value, optional hint below, `h-full` so tiles in a grid row stretch to equal height. `tone` colors the value only. A tile spans three subgrid rows (label, value, hint) of its parent grid, so values share one baseline per row even when a label wraps. Put tiles directly in a grid, and do not add `auto-rows-fr` to that grid. A clickable tile (a filter) is made with `onClick`, `selected` and `title` on `StatTile`: the tile then renders as a `<button>` that carries the same subgrid classes, `aria-pressed`, `focusRing` and a hover border. Never wrap a tile in a button, link or div, because the wrapper spans one grid row and breaks the alignment.
- `CloseButton` is the one close X. It uses the `iconTarget` and `iconVisual` pair, so it has a 44 px hit box on phones. `Modal` renders the top-right `CloseButton` (named "Close dialog") itself whenever it has a `header`; callers do not add one, and `closeDisabled` disables it. The `QuickSearch` palette header has its own. A dynamic title in a header carries `min-w-0 truncate`. When a `Modal` header has both a heading and a subtitle, wrap them in `<div className="min-w-0">` so they stack vertically on the left of `CloseButton`. Nested toggle descriptions and sub-controls indent with responsive `sm:ml-14` rather than unconditional `ml-14` so narrow phone viewports keep full text width.
- Sponsor name suggestions (Patterns, Cleanup) are `role="listitem"` cards above the pattern suggestions under a "Sponsor names" heading. A card is a kind badge, the sponsor name, a confidence and date line, a consequence sentence stated before approval (rename shows old and new name, merge lists Keep and Retire with the pattern count, not a sponsor says its patterns stay), the reasons, and one action row. Approve and Reject, or Undo, use `cardActionBtnMobileOnly` with `btnPrimary` and `btnOutline`, share one row at every width and are 44 px tall on coarse pointers. A 409 shows its plain-words message in the list's alert and refetches so the row drops. Sponsor suggestions have no bulk selection. In the export readiness result, each ready pattern shows its narrowest sharing tier as a `Badge` on the row's one metadata line, followed by `also` and the wider tiers in muted text, which may wrap at 320 px. A platform scope badge reads "Platform: <display name>" in the secondary tint, apart from the green podcast badge, and falls back to the id when the name is unknown.
- Numbers: `formatPercent` prints a whole-number percent with no decimals, and the same quantity uses the same label text in every place. Use the clock form `m:ss` (`formatTimestamp`) for positions, `Xm Ys` (`formatElapsed`) for elapsed or summed durations, and tenths of a second only in the editor scrub readout.

### Charts

- A chart with one series gets one accent on the bars that matter (the leading bar, or the bars inside the highlighted zone); the rest are the foreground color or the accent at low opacity.
- Use several hues only when the chart has several series and each hue means one series, and pair multi-series charts with a visible color legend so touch users do not depend on hover tooltips.
- The accent is `theme.primary` from `useThemeColors`, so it follows the selected theme.
- Grid lines and axis ticks use the border and foreground tokens.

## Copy

- Use sentence case for headings, buttons, tabs, menu items, labels, and dialog titles. Product nouns keep their capitals (Podping, LLM, OPML, RSS, API, URL, DAI, Whisper).
- Error text is "Could not <verb> <noun>." with a period. Add "Try again." only when a retry control sits beside it.
- Empty states are "No <things> yet." for lists the user fills, "No <things> match these filters.", and "No results for "<query>"." Always end with a period and put the primary action beneath where one exists.
- A held marker is "Needs review" (badge, filter option, row label). The episode page section is "Held for review (n)". Cleanup suggestions keep "Pending".
- "Confirm" and "Not ad" are the only marker decisions. "Approve" and "Reject" apply only to cleanup suggestions.
- Re-running detection is "Re-detect ads". The full pipeline is "Full reprocess".
- Use `reprocessMenuCopy` for episode and feed menus. YouTube actions describe SponsorBlock, patterns, captions, and the configured fallback. They must not promise an RSS-only AI pass.
- A nav label equals the page `h1`: "Feeds", "Add feed", "Patterns". Back links read "Back to feeds".
- A destructive confirm button repeats the verb and noun ("Delete pattern", "Delete 3 episodes") under a sentence-case question title ("Delete 3 episodes?"), not "Yes, delete".
- Adding is "Add <noun>" with the lucide Plus icon and no typed "+"; the pending state keeps the verb ("Adding feed..."). "Create" is only for objects the app generates.
- Cancel discards edits. Close is for a dialog with nothing pending; there is no "Done". Cue candidates use "Hide". "Dismiss" is only for a notice removed for good.
- Show confidence and scores through `formatPercent` with no decimals and the label after the number ("99% confidence", "87% match"). Positions use `m:ss` (`formatTimestamp`); elapsed or summed time uses `formatElapsed` ("2m 5s").
- Show timestamps through `formatDateTime`, with "-" for a missing value. Run logs keep UTC and label it.
- An accessible name contains the visible label. Use one title or `aria-label` per control, not two with different text.
- Use "and", not "&", in headings, labels, and sentences. The only exception is the editor footer's "Confirm & next".

## Data and feedback states

| State | Required behavior |
| --- | --- |
| Initial loading | Keep the page heading and context. Show a bounded skeleton or loading status. |
| Successful empty response | Explain what is empty and offer an appropriate next action. |
| Populated response | Keep filters, sorting, counts, and displayed results consistent. |
| Failure without data | State that data is unavailable and offer Retry. Do not claim no results or no active jobs. |
| Failure with cached data | Either label the data as stale or hide it with an error. Do not present it as current. |
| Mutation pending | Name the operation; prevent duplicate submissions. |
| Mutation failed | Preserve the draft and show an actionable error near the operation. |
| Partial success | Report completed and failed items separately; retry only the failed work. |

Associate visible labels with control IDs. Link help and validation with `aria-describedby`; expose invalid fields with `aria-invalid`. `NumberInput`, `DraftNumberInput`, and `TriStateSelect` forward `ariaDescribedBy`. An alert elsewhere in a form does not replace a field association.

Use a polite status announcement for successful saves and copies. Use an alert for errors requiring attention. Export and clipboard failures need visible feedback. A failure reason cannot exist only in a `title` tooltip; use readable text or a disclosure.

YouTube overrides wait for global settings before displaying inherited values. A failed query shows Retry, never an assumed "off" value. Numeric overrides show units and reject values outside the server's integer bounds. An explicit custom value may equal the current global value.

Add feed names RSS and YouTube in its input label. Advanced options apply to either source. Discard lookup results when the input changes, even if an aborted request later resolves.

## Dialogs and keyboard

`Modal` requires `ariaLabel` or `ariaLabelledBy`. Prefer a visible heading. Custom waveform editors use the same focus and Escape hooks.

- `Modal` takes `header` and `footer` props. The panel is a flex column and only the body scrolls. The header and footer stay pinned and inside the viewport at 320 to 390 CSS px. `dialogFooterBtn` derives from `btnBase`.
- The three dialogs that do not use `Modal` (ad editor, cue mark, cross-episode scan) apply the same `data-split` layout: pinned header and footer, scrolling body.

- Move focus inside on open; contain forward and reverse Tab, including any owned portaled controls.
- Make background content inert and lock background scrolling. Restore both when the dialog closes.
- Only the top dialog owns Escape. A popover inside it closes first. Return focus to the trigger if it still exists. Capture activation as well as focused elements: WebKit may leave a clicked button unfocused.
- Place dialogs above status and save bars; place their popovers above the dialog. Keep the panel inside the dynamic viewport and safe-area insets.
- Do not close data-entry dialogs on backdrop clicks. Dirty editors use `useDraftClose`; successful saves close without a discard prompt.
- Use Ctrl/Cmd+K for global quick search. Ordinary printable keys remain available to native controls, browser search, and assistive technology.
- Editor shortcuts run only when focus belongs to the editor. Ignore editable content, buttons, selects, sliders, composition, repeated keys, modifiers, and already-handled events.
- Use `PageTabs` for page sections with exclusive panels. Page tabs and section links wrap when they do not fit, so every section stays visible without horizontal scrolling. Episode detail uses the pills variant with `Ads`, `Transcript` and `Processing` tabs, and the detection sections stay stacked inside `Ads`. In-page section links (Stats and the Episode detail `Ad sections` bar inside `Ads` when two or more render) are anchors styled with `tabStrip` and `tabItem` (with optional `countPill` badges), not `role="tab"`. On the Settings page, `System status` stays above `Search settings...`, while the configurable sections below are organized into five categories (`General`, `AI and transcription`, `Detection`, `Output`, `Data and security`) with a sticky left category rail from `lg` (`1024px`) and a wrapping category bar below `lg`; inactive category wrappers stay mounted with `hidden` so unsaved drafts are preserved and settings search un-hides matching sections across all categories. `General` holds Appearance, Podcast discovery and the Global defaults section; `AI and transcription` holds the provider, model, failover and transcription sections. The Add feed mode toggle is a `SegmentedToggle` that stacks below 560 px.
- A dialog with exclusive sections (the pattern dialog: Details and Audio) uses `PageTabs` with `flush` inside the `Modal` header, so the tab row stays pinned above the scrolling body and its rule is the header rule. The panel renders only the active section; a draft in the other section is kept.
- Page tabs use one Tab stop, Left/Right, Home/End, `aria-selected`, and a named `tabpanel`. Navigation links and filter buttons retain their own semantics.

## Saves, resets, and destructive actions

Each section states when its values are committed:

| Save policy | Presentation and protection |
| --- | --- |
| Explicit page save | Show Save Changes while dirty; retain values after failed saves. |
| Explicit section or field save | Put Save or Apply beside the owned values; register the draft independently. |
| Save on blur | Explain when the field saves; keep failed values dirty and retryable. |
| Immediate setting | State that changes apply immediately and report save failure. |
| Local appearance | Apply immediately; expose the selected mode programmatically. |

Keep independently saved drafts mounted when sections collapse. A query refresh must update clean values without replacing edited values. Clear a draft only after its save succeeds, and prevent edits while a save will replace the form. Compare values with their saved baseline so reverting an edit removes the guard.

Feed metadata has Save metadata and Cancel actions. Show success beside the stable save label. Artwork uploads announce pending, success, and failure states. Disable conflicting operations while requests run, including cookie save/clear, key save/test, and settings save/reset.

Register unsaved state with `useUnsavedChanges` so router navigation, unload, pull-to-refresh, and app updates respect it. The global Save Changes button does not save independent sections. New independently saved sections must register their own drafts. `useDraftClose` handles explicit discard decisions in editors.

A service-worker update waits for the user's Reload to update action. Disable that action while registered drafts exist. A hidden tab is not proof that its work is saved.

Feed deletion, resets, and replace-mode imports use `ConfirmModal`. Name the object and consequence, provide Cancel, disable duplicate submissions, and retain errors for retry. Never require a second click within a timer. Do not translate a generic confirmation into a destructive default action.

## Contrast, hierarchy, layers, and motion

- Normal text requires at least 4.5:1 contrast against its rendered surface. Test ordinary text, muted text, status text, links, solid controls, hover states, and tinted badges across every theme and mode. `themes.test.tsx` enforces this for every theme pair; a ported palette moves lightness, never hue, to pass. Body text clears 9.5:1 and muted text 7:1 on card and page surfaces, so both are AAA and the hierarchy between them survives; colored text, button labels and badge tints keep the 4.5:1 AA floor.
- A theme with one mode shows "(dark only)" or "(light only)" in the Appearance picker, with the fallback named in its title, and each theme card displays a 3-swatch palette preview (`background`, `card`, and `primary`). The missing mode renders the default Slate palette.
- Use the appropriate paired foreground token. Being token-based does not prove sufficient contrast. Disabled controls and decorative marks require separate interpretation; do not dilute active text with opacity.
- Feed cards lead with artwork and title; the processed bar under the status pills reads processed of total.
- Card and section titles use `cardTitle` (18 CSS px, 600) and sub-headings use `subHeading` (14 CSS px, 600), always `text-foreground`. Data cards pad with `cardPad` (16 CSS px) and section cards with `sectionPad` (24 CSS px).
- Use one visible page `h1` at 24 CSS px, section headings at 18 CSS px, and consistent summary-card labels/values. Keep numeric column headings aligned with their values.
- Use `pageHeader`, `pageTitle`, and `pageDescription`: 24 CSS px titles, 16 CSS px header gaps, 24 CSS px bottom spacing, and actions below the title on phones.
- Episode header: metadata chips sit on one non-wrapping line and the action buttons on their own non-wrapping line. Compact the chips or buttons only below 361 CSS px. The one exception is an audio-removed episode. Its "Audio removed" chip follows the status badge on the same line when it fits. The row wraps only in that case, so the chip drops to the next line instead of overflowing or truncating.
- Counter cards place the value above the label, left aligned. Metric cards place the label above the value and may add details. Both use 20 CSS px bold tabular values, 12 CSS px labels, and 16 CSS px outer padding. Metrics nested within a larger card may share its surface.
- Summary cards in the same row align their values and label starts, including clickable cards. Use an explicit shared layout; native button centering must not shift content when a neighboring label wraps.
- Layer order: sticky navigation 30, ordinary popovers and save bars 40, status bar 50, dialogs 60, dialog-owned popovers 70. Nested dialogs follow DOM order within the dialog layer.
- The status bar reports its measured occupied height to the root shell, before the update notice and page content. Sticky navigation and the mobile menu use the same inset. Do not reserve an unconditional gap or assume that safe-area padding is zero.
- Respect `prefers-reduced-motion` for spinners, copied-state animation, transitions, and smooth scrolling. Keep loading and status information understandable without animation.

## Review evidence

A UI PR includes affected routes, widths, input modes, and before/after images from the real components. State whether it used actual records, failed requests, or proposals. Never present an edited screenshot as an implemented screen.

CI runs type checking, lint, unit tests, guide parity, and browser contracts. The browser suite runs Chromium and WebKit at 320, 390, 768, and 1440 CSS px. It uses an unavailable backend for failure flows and checks accessible form names with axe.

Set `MINUSPOD_POPULATED_URL` to a disposable instance URL ending in `/ui` for populated editor, player, and YouTube checks. Set `MINUSPOD_STORAGE_STATE` to a local Playwright authentication-state file when login is required. These checks use existing records, including a YouTube feed with a completed episode; CI skips them without a populated instance.

Keep backups, authentication state, subscriber addresses, and private configuration out of commits and published evidence. A database-only restore cannot verify successful audio playback. Abort missing-media requests during layout checks because requesting a missing processed file can enqueue processing. Record that limitation separately from layout and error-state results.

Record exceptions with the affected control, reason, owner, and follow-up issue. Browser emulation does not replace physical iOS checks for keyboards, safe areas, VoiceOver, or installed PWA updates.
