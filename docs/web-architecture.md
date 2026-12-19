# Web application architecture

The web client is a single Vite/React application using local React state and a shared fetch wrapper in `web/src/api.ts`. `App.tsx` owns the authenticated session, active organization, farm/pond reference data, top-level navigation, and the selected pond. `SectionView.tsx` implements the operations overview and organization-level views; `PondWorkspace.tsx` is mounted for an explicitly selected pond; `ManagementForms.tsx` contains forms for supported admin mutations.

## Authentication and tenancy

Login and organization selection use `/auth/login` and `/auth/select-organization/{organization_id}`. The browser-tab session token is stored in `sessionStorage`; requests send it as a bearer token. Authenticated 401 responses clear the session. All organization-scoped queries are made with that token and the active organization is encoded in the issued token by the backend. The client hides admin-only create, resolve, activate, and configuration actions for operator roles; the API remains authoritative for authorization.

## API and data boundaries

The shared API helper adds JSON and authorization headers, handles HTTP errors, and supports abort signals. `/health` is queried without a token and reports API/database availability. The overview uses existing per-pond status, risk summary, sensor health, forecast, recommendation and notification endpoints; endpoint failures render as unavailable rather than being counted as healthy. Dashboard intelligence requests are bounded to five ponds at a time. Dashboard data refreshes when the operator uses Refresh or completes a supported mutation; there is no push or automatic polling contract. Page data comes from the existing FastAPI endpoints. Reading history uses the API's latest-record `limit` parameter; it does not support cursor pagination or date predicates. The UI therefore discloses the latest-500 record boundary and filters those records client-side. Pond readings have no sensor-channel foreign key, so the UI does not attribute measurements to a specific physical probe.

Forecast, risk, sensor-health, notification and alert history screens use the backend's persisted response models. Risk evidence is summarized as factors and recommendation text, with raw evidence available in a disclosure. Notification delivery is shown only from persisted outbox/history responses; provider acceptance is not presented as confirmed delivery. Device credentials are displayed only from the one-time provisioning response and are not stored in browser storage.

## Quality checks

CI installs from `web/package-lock.json`, runs Vitest component/client checks, runs the TypeScript project check, runs Oxlint, and builds production assets. UI tests mock HTTP at the shared API boundary. They verify important client interaction paths but do not replace end-to-end testing against a running database, worker set, and real provider configuration.

The web service also exposes an exact `WEB_ALLOWED_ORIGINS` allowlist for browser CORS. Local defaults cover Vite ports 5173 and 4173 on `localhost` and `127.0.0.1`; production deployments must configure the deployed HTTPS origin explicitly. Browser smoke tests in `web/e2e` use a real backend and a disposable, pre-seeded test account/database. Run them with `E2E_BASE_URL`, `E2E_EMAIL`, and `E2E_PASSWORD` set, after installing the Playwright Chromium browser. They are kept outside the existing CI web job because that job does not provision a backend database or test account.
