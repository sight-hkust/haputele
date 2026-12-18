# HapuTele Storybook

Storybook uses the real Next.js pages, layouts, clinical modules and primitives. The [codebase walkthrough and complete feature inventory](CODEBASE.md) is also available inside **Start here / Codebase walkthrough**; **Start here / Using this Storybook** explains the interactive journeys and preview limits.

## Run

From `frontend/`, using Node 24 (verified):

```bash
npm ci --legacy-peer-deps
npm run storybook
```

Default URL: http://localhost:6006. If that port is occupied:

```bash
npm run storybook -- --port 6016
```

To expose it on the network:

```bash
npm run storybook -- --host 0.0.0.0 --port 6016 --ci
```

Open `http://<server-ip>:6016/` from another device. Verify a clinical story, not only the manager's HTTP response. Plain network HTTP does not expose `crypto.randomUUID`, so scenario resets use a render counter rather than a security token. All eight interactive journeys were verified over non-local HTTP.

No API, Postgres, object store, LiveKit, Resend credentials or `.env` file is required. Storybook forcibly uses the same-origin `/api` prefix and MSW intercepts it; a configured production `NEXT_PUBLIC_API_URL` is not used. Likewise the Kratos screens use `/.ory/kratos/public`, which their stories answer with static flow fixtures; no Ory service is needed. The generated worker in `frontend/public/mockServiceWorker.js` is registered only by the Storybook preview, not the application.

## Build

```bash
npm run build-storybook
npm run typecheck
npx biome check src/stories .storybook
```

`frontend/storybook-static/` is a portable static site and is gitignored. Serve it over HTTP or HTTPS, not `file://`, at the origin root to match application paths. API previews work on plain network HTTP as well as localhost; browser features such as camera access still require a secure context. No production frontend/server build or API generation is required to build Storybook.

## Catalog

The integrated catalog contains 341 canvas stories, 72 interaction plays and 55 documentation entries:

- **Start here:** usage, architecture, complete route/feature map, role stories, backend-only capabilities and implementation gaps.
- **Journeys / End to end:** initialize clinic; sign in/search/open patient; signed-consent registration; atomic queue booking; consultation draft/review/sign/follow-up; invite doctor; approve application; update institute identity.
- **Screens / Public:** root routing, login/denials, setup, new/rotation/expired onboarding, phone capture/expiry, not-found.
- **Screens / Healthworker:** daily worklist, on-demand booking/deep links, retained workspace drafts, loading/empty/error; patients/intake; queue; availability; exports; seven appointment lifecycle states and expired master consent.
- **Screens / Doctor:** daily worklist/planning calendar/readiness; patient safety context; draft/live-panel/locked consultation; availability; practice profile.
- **Screens / Administration:** invites/roster/errors/approval/setup/rejection, healthworker accounts, system settings, mixed roster and invite/manual doctor creation.
- **Clinical:** demographic/intake/profile/picker/context; vitals/photos; forms/list/calendar/cockpit; queue intake/duplicate confirmation/booking/cancel; patient review/history; 15-minute slot selection; 30-minute week painting; all structured consultation editors/review/sign/follow-up states; doctor stamp upload/crop/rotation/transparency; video availability and unconfigured-service error.
- **Primitives, Shell and Marketing:** real controls/variants, calendar keyboard/bounds, error/retry/reference, loading/empty, dialogs, image/camera/QR, signature canvases/input, four-role chrome, version states and login graphic.

Canvas stories with a `play` function execute the user interactions automatically. The **Interactions** panel shows the steps and assertions; replay/reset restores fresh synthetic API records and React Query/auth state. Full-screen route stories navigate between the real pages inside one scenario. Ctrl/Meta-click and external/download links keep native behavior. Normal isolated component links use framework router action mocks.

## Files and extension points

| File | Responsibility |
| --- | --- |
| `frontend/.storybook/main.ts` | Next.js/Vite framework, docs/a11y addons, static assets, alias and API isolation |
| `frontend/.storybook/preview.tsx` | Self-hosted original fonts/styles, real providers, fresh-per-render MSW lifecycle and story sorting |
| `frontend/src/stories/fixtures.ts` | Typed, entirely synthetic domain records; dates relative to current clinic day |
| `frontend/src/stories/scenario.ts` | Scenario options and explicit stateful API response handlers |
| `frontend/src/stories/screen.tsx` | Story-only App Router navigation and real route/layout composition |
| `frontend/src/stories/journeys.stories.tsx` | Actual multi-screen/form user journeys |
| `frontend/src/stories/screens/` | Role/public route and state coverage |
| `frontend/src/stories/clinical/`, `primitives/`, `shell/`, `administration/` | Focused real-module stories |
| `frontend/src/stories/downloads.ts` | Valid labelled synthetic PDF/XLSX/ZIP samples for download controls |
| `frontend/src/stories/*.mdx` | Walkthrough and guide inside the sidebar |

Add stories with the existing CSF3 pattern, real module imports and `scenario({ role, appointmentStatus, ... })`. A story's local MSW handler array overrides the shared handlers in order; the preview appends a freshly created base scenario. Unknown `/api` operations fail visibly with `storybook_unimplemented_endpoint` rather than reaching a real backend or receiving an invented success. Add the real operation's wire shape before relying on a new query/mutation. Do not manually edit `src/gen`.

The route harness preserves a page on query-string changes (queue deep-link consumption) but remounts it when pathname changes. Numeric route parameters and public tokens are supplied through the framework navigation mocks. It does not replace production auth or routing code. The root/server redirect is represented by its real destination; this is not a Next server runtime.

Dates use the real clock. Current-day fixture appointments remain visible in calendar stories, but an available booking slot may have elapsed by the time a story is opened. No clock replacement conceals production past-slot behavior.

## Verification and limits

The clinical UX verification exercised **all 59 actual interaction plays on the live preview**, including all eight end-to-end journeys. Coverage includes incomplete intake validation, partial prescription save/reopen/correction, unsaved exit protection, submit-only follow-up warnings, preserved booking drafts, dialog focus/dirty dismissal, signature resize/upload and keyboard/interval availability editing.

Settled desktop, tablet and 390px previews were inspected for worklists, consultation, consent, completed prescription and availability. The reported mobile photo-header overflow and unnamed queue/time controls were corrected and reverified. DOB stayed identical in America/Los_Angeles and Pacific/Auckland browser zones. This was not a rerun of every noninteractive canvas or a full accessibility-compliance audit.

TypeScript, scoped Biome, production Next build and Storybook build passed. Vite still reports client-directive/sourcemap and large-chunk warnings; they are not suppressed. Six consultation backend tests passed against isolated PostgreSQL/object storage, including partial-medication draft preservation and signing rejection. A separate real Next/API synthetic encounter verified draft reopening, native browser Back/sign-out protection, cross-role meeting/notes/completion polling, follow-up queue creation and prescription loading. That smoke did not connect a real video room or send email.

The single-family typography pass reran all 59 interaction plays over non-local HTTP with no play failures. The clinical preview loaded only Inter; computed labels were 14px and editable clinical text 16px. Brand lettering is SVG artwork, and Sinhala/Tamil sample input rendered through local fallback fonts. Independent visual checks covered clinical, administrative and public screens at 320px, 390px, 1024px and 1440px, plus 720px desktop-zoom-equivalent reflow. Small booking-time chips and a narrow intake-header overflow were corrected and reverified. Accessibility reporter warnings remain in 18 stories; passing interaction plays are not accessibility certification.

Exploratory 195 CSSpx layouts still overflow in authenticated navigation and some action groups. That is below the 320 CSSpx reflow reference used here, and halving a phone viewport does not reproduce mobile pinch zoom; this pass does not establish support for either case.

The independent shipping-review corrections added regression plays for delayed profile/vitals saves and retry, calendar-only DOB dismissal, exact multi-entry Back/Forward restoration, no-op exit rearming, native fragment entries, delayed explicit Cancel, consent-renewal readiness, and focused-field visibility. All 72 actual plays passed, with navigation rerun after its final corrections; both terminal state and error channels were checked. Production Next.js routing was separately exercised through a temporary synthetic-API proxy: Back/Forward Stay restored exact routes and retained edits, saved Back added no sentinel, native Back/sign-out protected dirty work, a failed profile save retained entries for retry, a fragment followed by Back preserved protection, and a held server-component Cancel transition prompted once. This proves the router integration, not backend transaction or provider behavior.

- **Video:** no usable LiveKit token is issued and no clinical room is contacted. Start/join uses the real `livekit_not_configured` error; fixture lifecycle states are UI examples, not a performed call.
- **Email:** invite/approval records are synthetic. No Resend delivery, provider callback or suppression is tested.
- **Consent/signatures:** canvas journeys draw pixels; saved signature/stamp images are illustrations. These are not legally valid signatures/consents or real patient records.
- **Camera/phone:** deterministic denied/unsupported/no-device/expired states are included. Success requires camera hardware/permissions and a real reachable backend for companion-phone transfer. Preview tokens are inert.
- **Downloads:** real UI handlers create browser downloads from valid synthetic PDF/XLSX/ZIP blobs. Their content is explicitly nonclinical; production PDF formatting, export filtering and manifests require server integration verification.
- **Security/transactions:** MSW is not a database or security implementation. Server ACLs, cookie/CSRF enforcement, row locks, uniqueness, audit trails and atomic transactions remain backend responsibilities.
- **Accessibility:** shared dialogs now use native focus containment and dirty-dismiss confirmation; availability supports keyboard and interval entry, and the reviewed queue/time controls have accessible names. The addon remains a diagnostic tool, not a compliance certification.

Primary integration references: [Storybook Next.js/Vite](https://storybook.js.org/docs/get-started/frameworks/nextjs-vite), [MSW Storybook addon CSF3 integration](https://github.com/mswjs/msw-storybook-addon#csf-30). Storybook 11.0.3 and MSW addon 3.0.3 are pinned in the lockfile. Storybook must stay at 10.6.2 or newer while Next.js is 16.4 or newer: earlier app-router mocks crash on `parentRenderTree.data`. On TypeScript 7.0, Storybook reads Controls and the args table through the builder's `react-docgen` devDependency and prints a warning about it on every start; TypeScript 7.1 or newer turns on its server-side docgen and retires that dependency.
