# Tubearchivist frontend

React 19 + TypeScript + MUI, built with Vite. Upstream's structure, with the
PHY6 fork's queue controls on the downloads page.

## Folder structure

```
src ┐
    ├───api
    │   ├───actions   // write calls (POST, PUT, DELETE) to the backend
    │   └───loader    // read calls (GET) to the backend
    ├───components    // React components used by pages
    ├───configuration // application configuration
    │   ├───colours   // css loader for themes
    │   ├───constants // global constants and UI copy tables
    │   └───routes    // route definitions for Links and react-router-dom
    ├───functions     // helpers and hooks
    ├───pages         // one component per route
    ├───stores        // zustand stores
    └───test          // vitest setup (jsdom + jest-dom matchers)
```

## Gates

All five run without a backend; run them before reporting a change as done.

```bash
npm test              # vitest: unit and component tests, jsdom, ~4 s
npx tsc --noEmit      # type check (the build also does this)
npm run lint          # eslint
npm run format:check  # prettier, config in .prettierrc
npm run build:deploy  # vite production bundle
```

`npm run format` rewrites files to the prettier style; `format:check` is the gate.
`npm run dev` serves the app against the backend URL in
`src/configuration/getApiUrl.ts`.

## Tests

Tests live next to the code as `<name>.test.ts(x)` and run in jsdom through
`vitest.config.ts`, kept separate from `vite.config.ts` so the typechecker plugin
does not load inside the test process. Two habits keep them useful:

- **Test behaviour through the DOM**, not internals: render, interact with
  `@testing-library/user-event`, assert on what an operator can see.
- **Keep presentational components controlled.** The queue's search and filter row
  (`components/QueueSearchPanel.tsx`) takes values and reports `(key, value)`
  changes; it never owns URL state. That is what makes the page testable and the
  row reusable.

## Settings pages

A settings page is a long flat list of rows, so the row shape lives once:
`components/SettingsField.tsx` renders the `settings-box-wrapper`, the label, and
either an `InputConfig` (number / text) or a `ToggleConfig`, with props
discriminated on `type` so a number field cannot be handed a string setter.

A section is a table of descriptors and one `map`:

```tsx
const subscriptionFields: SettingsFieldProps[] = [
  { label: 'Videos page size', name: 'subscriptions.channel_size', type: 'number',
    value: videoPageSize, oldValue: config?.subscriptions.channel_size ?? null,
    setValue: setVideoPageSize, onUpdate: handleUpdateConfig },
  ...
];

{subscriptionFields.map(field => <SettingsField key={field.name} {...field} />)}
```

Adding a setting is then one state, one descriptor row, and its backend key - not
another twelve-line block of JSX. `SettingsApplication.tsx` has its Subscription
Scan section migrated; the other sections still carry the inline rows and are
worth converting the same way when they are next touched.

## The downloads page

`pages/Download.tsx` owns the queue's URL search params, the fetch and the
optimistic per-row status overrides. The purely presentational parts live beside
it:

- `components/QueueSearchPanel.tsx` — type / channel / error / search / sort row.
- `components/SortHelpLine.tsx` — says whether the chosen order is the order the
  downloader works in.
- `configuration/constants/QueueSorts.ts` — the sort table, mirroring
  `backend/download/views.py`; `QueueSorts.test.ts` fails if the two drift.
- `configuration/constants/QueueUiTips.ts` — tooltip copy for every queue control.
