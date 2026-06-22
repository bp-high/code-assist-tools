# swipeable-tabs — house style & architecture

`swipeable-tabs` spans 154 symbols across 1 source areas. Follow the conventions below; prefer existing patterns and mirror the closest example when adding code.

## Project map

Here's the rewritten section body:

---

A single-package React library (`@tarragon/swipeable-tabs`) — a tab strip whose panels can be switched by swiping (touch + mouse). React/Emotion are **peer** dependencies (`react ^16.8`, `@emotion/styled`, `@emotion/core`); the package ships zero runtime `dependencies`. Source is six files in `src/`, bundled by webpack to `dist/`. There are no tests.

| File | Role | Key exports |
| --- | --- | --- |
| `src/index.ts` | Barrel; re-exports everything from the three component files | — |
| `src/Tabs.tsx` | Top-level orchestrator (`memo`-wrapped `TabGroup`) | `Tabs`, `TabGroupProps` |
| `src/Tab.tsx` | `Tab` (marker child) + `TabHeader` (the clickable strip item) | `Tab`, `TabHeader`, `TabProps` |
| `src/SwipeableTabs.tsx` | Gesture engine + animated panel container | `SwipeableViews`, `SwipeableContainer`, `ISwipeContainer` |
| `src/styles.ts` | All Emotion `styled` components + the `TabBarStyle` theme type and `defaultTabBarStyle` | `TabBarStyle`, `defaultTabBarStyle`, `TabPane`, `TabItem`, `TabSelector`, … |
| `src/safeGet.ts` | A dependency-free `lodash.get` clone | `default` (`getProp`) |

**The component is fully controlled, keyed by tab *label* (not index, not React key).** The parent owns selection: pass the active tab's `label` string as `value`, and update it in `onChange`. Internally everything is derived by `children.map(c => c.props.label).indexOf(value)` (`Tabs.tsx:90,100`), so **every `<Tab>` needs a unique `label`** or selection breaks.

```tsx
const [tab, setTab] = useState("Home");
<Tabs value={tab} onChange={({ label }) => setTab(label)}>
  <Tab label="Home">…panel…</Tab>
  <Tab label="Profile">…panel…</Tab>
</Tabs>
```

`Tab` itself is a near-noop: it just renders `children` (`Tab.tsx:38`). `TabGroup` passes the same `children` array twice — as panel views into `SwipeableViews`, and as `label`-bearing nodes to build the `TabHeader` strip. Don't add logic to `Tab` expecting it to run; it's effectively a typed marker for `label` + content.

**`SwipeableTabs.tsx` is the only non-trivial code.** It tracks one mutable `touchData` ref across native `touchstart/move/end` + `mousedown/move/up` listeners (attached imperatively in a `useEffect`, `:268`), and animates by writing `el.style.transform`/`transition` directly rather than through React state. A swipe commits (`onSwipe`) only when horizontal `deltaX` exceeds `viewWidth / 3` and horizontal velocity beats vertical (`:222–234`). `isExtreme` blocks dragging past the first/last view. Edits here must preserve the imperative DOM-mutation style and the `useCallback` dep arrays feeding the listener effect.

**Styling flows through one `styleProps: TabBarStyle` object**, read with `safeGet(styleProps, "key", defaultTabBarStyle.key)` in every styled component so partial themes are safe. When adding a style knob: extend `TabBarStyle`, add its default to `defaultTabBarStyle`, and consume it via `safeGet` — never read `styleProps.key` directly (it'll throw on partial props). `tabBarCSS` / `tabItemCSS` are raw CSS-string escape hatches appended last.

**Known fragile spots** (don't "fix" without intent): `isTargetBlacklisted` relies on `e.path` (`SwipeableTabs.tsx:86`), a Chromium-only event field, so `blacklistedElement` is non-portable; child-type validation is commented out (`Tabs.tsx:65`), so non-`<Tab>` children fail silently. Build with `yarn build` (webpack `-p`); `package.json` `types` points at `dist/index.d.js` (note: not `.d.ts`).

## Naming

Here's the rewritten section:

```markdown
All five symbol families are *parallel axes* of the same gesture-tracking state object: the `touchData` ref's type in `src/SwipeableTabs.tsx` (lines 6–20). Keeping the prefixes consistent is what lets you read a swipe as `(Current − Start) → Delta → Velocity` across both X and Y axes at a glance, and it keeps the `...touchData.current` spread updates in `onPointerMove`/`onPointerUp` mechanical and diff-able.

Rules:

- **`Current*` / `Delta*` / `Velocity*`** always come in `X`/`Y` pairs — never add one axis without the other. They mirror `Start*`: `deltaX = currentX - startX`, `velocityX = (currentX - startX) / (timeStamp - startTime)`. There is also a time triple (`startTime` / `currentTime` / `deltaTime`) — same pattern, so a time delta is `deltaTime`, not `timeDelta`.
- **`Tab*`** prefixes the public component surface (`Tab` in `src/Tab.tsx`, `Tabs` in `src/Tabs.tsx`, `tabLabels`); don't invent `TabPane`/`Panel` synonyms — a swipeable page is a "view" (`views`, `selectedView`, `viewWidth`), which is deliberately distinct from a tab.
- **`Style*`** namespaces the styled-component / style objects in `src/styles.ts`.

The canonical shape every name plugs into:

```ts
type TouchData = {
  startX: number;
  startY: number;
  currentX: number;
  currentY: number;
  deltaX: number;
  deltaY: number;
  velocityX: number;
  velocityY: number;
};
```

When you read or write any one of these fields, assume the matching `X`/`Y` (or start/current/delta) sibling exists and keep it in sync — most bugs here come from updating `deltaX` but not `deltaY`.
```

A couple of judgment calls worth flagging:
- I dropped the literal "`Current`-family" framing into the X/Y-pairing rule because in this repo those prefixes aren't free-standing families — they're columns of one `touchData` record. That's the actual constraint an agent needs (keep pairs in sync), which the prose-only draft missed.
- I added the `view` vs `tab` distinction since it's the most likely naming mistake here (the components are "Tabs" but the swipeable pages are "views"), and it's the kind of thing static prefix analysis won't surface.

## Component notes

Here's the rewritten section body:

---

A headless, swipe-enabled tab library (React + `@emotion/styled`). Public surface is `src/index.ts`, which re-exports everything from three files. The data flows one direction: `Tabs` owns selection, `SwipeableViews` owns gestures, and they sync the same DOM `<hr>` ink bar by direct style mutation — not React state.

**The three layers:**

- **`src/Tabs.tsx`** — `Tabs` (a `memo`'d `TabGroup`) is the only stateful entry point. It is *controlled*: you pass `value` (the selected tab's **label string**, not index) and an `onChange({ label, key })`. It does not track selection internally — derive the active index everywhere via `children.map(c => c.props.label).indexOf(value)`. Children must be `<Tab label="...">` elements; their `label` props are read directly off `child.props.label`.
- **`src/Tab.tsx`** — Two distinct exports. `Tab` is a marker/passthrough (`return <>{children}</>`) that exists only to carry the `label` prop and render panel content. `TabHeader` is the actual clickable header chip. Don't confuse them.
- **`src/SwipeableTabs.tsx`** — `SwipeableViews` (a `memo`'d component) handles all touch/mouse panning. It attaches native listeners imperatively in a `useEffect` (`touchstart/move/end/cancel` + `mousedown/move/up`), not via React's synthetic `onTouch*` props — so gesture logic lives outside the React render path and mutates `containerRef.current.style.transform` directly.

**Critical conventions an agent must follow:**

- **Selection is by label, not index.** Tab labels must be unique — `indexOf(value)` and the `key={child.props.label}` in `Tabs.tsx:83` both assume it. Duplicate labels break selection silently.
- **The ink bar is driven by raw DOM, in two places.** `inkBarRef` (an `<hr>` = `TabSelector` in `styles.ts`) is positioned by setting `marginLeft` imperatively during a swipe (`SwipeableTabs.tsx:180`) and on click (`Tabs.tsx:54`). If you change ink-bar layout, update both call sites and `TabSelector` in `styles.ts`.
- **Always read nested values through `safeGet` (`src/safeGet.ts`).** It's a Lodash-`get` clone used pervasively in `styles.ts` to pull style props with defaults. Never assume `styleProps.x` is defined — use the default from `defaultTabBarStyle`:

  ```ts
  background-color: ${({ styleProps }) =>
    safeGet(styleProps, "barColor", defaultTabBarStyle.barColor)};
  ```

- **Swipe commits at ⅓ view-width.** A drag past `viewWidth / 3` advances a page; otherwise it snaps back (`SwipeableTabs.tsx:234`). Vertical-dominant gestures (`|velocityY| > |velocityX|`) are ignored so the inner `overflow-y: auto` scroll still works. `isExtreme` blocks overscroll at the first/last view.
- **`blacklistedElement`** lets callers exempt sub-elements from swiping by `className`/`id`/`nodeName`; it relies on `e.path` (Chromium-only) in `isTargetBlacklisted` — beware in non-Chromium targets.

**Styling** is centralized in `src/styles.ts`: all `styled` components plus `TabBarStyle` and `defaultTabBarStyle`. The styling contract is the `TabBarStyle` object passed as `styleProps` (colors, `size` keyed into `tabSizes`, `tabPosition: "top" | "bottom"` which flips `flex-flow` to `column-reverse`, etc.). Per-instance overrides go through the `tabBarCSS` / `tabItemCSS` raw-CSS-string escape hatches, interpolated at the end of `TabPane` / `TabItem`.
