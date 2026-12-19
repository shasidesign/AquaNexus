# AquaNexus Web Console

The web console is a React, TypeScript and Vite application for organization-scoped pond operations. It uses the existing FastAPI bearer-token APIs and does not contain backend credentials.

## Setup

From the repository root:

```powershell
cd web
npm ci
$env:VITE_API_URL = 'http://localhost:8000'
npm run dev
```

`VITE_API_URL` is optional and defaults to `http://localhost:8000`. For a deployed console, set it to the public HTTPS API base before building. Vite environment values are public; never put secrets in them.

## Features

- Login, session persistence for the browser tab, logout, organization switching, and clearing the session after an authenticated API request returns 401.
- Operations overview with farm/pond totals, critical and open alerts, latest pond readings, per-pond risk distribution, sensor/gateway reliability, forecast summaries, risk recommendations, unread notification count and API/database connectivity.
- Farm and pond listings with pond Workspace navigation.
- Pond Workspace for water readings, forecasts, risk summary, sensor health, alerts and recommendations.
- Analytics with time-window filtering of the latest readings returned by the API, plus forecast and risk summaries.
- Device and sensor health views, with admin-only device registration and one-time credential display.
- Alert acknowledgement, admin-only resolution, and false-alarm feedback.
- In-app notifications, preferences, policy listing/activation and delivery worker status where authorized.
- Admin sensor health configuration editing.

All operational records come from authenticated endpoints. Empty and unavailable states are shown when records are absent or requests fail. The readings API accepts a limit but no time filter or pagination; charts explicitly disclose that they cover only the latest 500 records. Risk recommendations are review prompts from the backend, not treatment instructions.

## Quality checks

```powershell
npm ci
npm test
npm run typecheck
npm run lint
npm run build
```

`npm run build` performs the TypeScript project build before generating production assets. CI runs web tests, TypeScript, lint, and the production build.

### Real-browser smoke checks

The browser smoke suite talks to a real API and database; it does not mock API responses. Start the web app and backend against a disposable test database, register an isolated admin account, and create at least one pond. Then run:

```powershell
$env:E2E_BASE_URL = 'http://127.0.0.1:4173'
$env:E2E_API_URL = 'http://127.0.0.1:8765'
$env:E2E_EMAIL = 'admin@example.test'
$env:E2E_PASSWORD = 'your disposable test password'
$env:E2E_POND_NAME = 'QA Blue Pond'
$env:E2E_SECOND_ORG_NAME = 'QA Secondary Organization'
$env:E2E_SECOND_ORG_FARM_NAME = 'QA Isolated Secondary Farm'
$env:E2E_ALERT_MARKER = 'QA isolated non-critical water warning'
# Optional when Chromium is already installed in a non-default location:
$env:PLAYWRIGHT_CHROMIUM_EXECUTABLE = 'C:\path\to\chrome.exe'
npx playwright install chromium
npm run test:e2e
```

The suite checks login/API connectivity, pond navigation and refresh, high-impact accessibility findings, and horizontal overflow at desktop, tablet, and mobile widths. Do not use production accounts or a production database. The current CI web job already covers unit tests, typecheck, lint, and build; browser checks require a seeded API/database and are run separately.

## API surfaces used

`/health`, `/auth/login`, `/auth/select-organization/{id}`, `/farms`, `/ponds`, `/ponds/{id}/status`, `/ponds/{id}/readings`, `/alerts`, `/alerts/{id}/{acknowledge|resolve|false-alarm}`, `/devices`, `/health/devices/{id}`, `/sensors`, `/sensors/{id}/health`, `/health/ponds/{id}`, `/health/config`, `/forecasts/ponds/{id}/latest`, `/risk/ponds/{id}/summary`, `/risk/ponds/{id}/recommendations`, `/notifications`, `/notifications/preferences`, `/notifications/policies`, and `/notifications/worker-status`.

The app only offers controls supported by these APIs. Farm and pond editing is unavailable in the current API (creation and pond priority updates are supported). Per-alert delivery history is shown where backend records exist. Readings cannot be attributed to individual channels because the reading schema has no sensor-channel identifier. See `docs/web-architecture.md` for architecture and data boundaries.
