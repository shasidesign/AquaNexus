# End-to-End Validation Summary

## Executed Real-Browser Playwright E2E (`web/e2e/operations.spec.ts`)
Ran against a **disposable SQLite database** (`e2e_disposable_4.sqlite3`), isolated FastAPI server (`http://127.0.0.1:8768`), isolated Vite dev server (`http://127.0.0.1:4174`), and local Google Chrome (`C:\Program Files\Google\Chrome\Application\chrome.exe`):

- **Result**: **10 passed (42.9s), 0 failed, 0 skipped**.
- Verified user journeys in real Chromium:
  - Sign-in, API connectivity status, session persistence, and sign-out.
  - Navigation, pond workspace, and direct-link refresh.
  - Farm and pond creation routing directly into the new pond workspace.
  - Organization switching and multi-tenant isolation (`QA Primary Organization` vs. `QA Secondary Organization`).
  - Alert acknowledgement and false-alarm feedback persistence across page reload.
  - Notifications view, risk distribution, sensor health, forecasts, and recommendations.
  - Keyboard navigation and sign-out.
  - `axe-core` critical/serious accessibility checks and horizontal-overflow checks across desktop, tablet, and mobile viewports (`1440×900`, `1366×768`, `768×1024`, `390×844`, `360×800`, `320×720`).
- **Database isolation**: Persistent TimescaleDB (`1` user, `2` orgs, `1` farm, `3` ponds, `4032` readings) and Docker volumes were never touched.

## Executed Non-Destructive Live Stack Smoke Checks
Against the running local Docker stack (`http://127.0.0.1:8000` and `https://localhost`):
- `GET http://127.0.0.1:8000/health` → `200` (`{"status":"ok","db":true}`)
- `GET http://127.0.0.1:8000/openapi.json` → `200`
- `GET http://127.0.0.1:8000/ponds` (unauthenticated) → `401`
- `POST http://127.0.0.1:8000/auth/login` (invalid credentials) → `401`
- `GET https://localhost/health` (via Caddy) → `200`
- `GET https://localhost/internal/mqtt/authenticate` (via Caddy) → `404`
- `GET https://localhost/metrics` (via Caddy) → `404`

## Automated Isolated Suites (Verified in This Session)
- **Backend**: `139/139` passed (includes Level 5 security & Level 6 validation/MQTT/calibration/DO-override tests).
- **ML**: `46/46` passed.
- **Web**: `17/17` Vitest tests, `tsc -b`, `oxlint` (`0` warnings/errors), `vite build`, `npm audit --omit=dev` (`0` vulnerabilities).
- **Mobile**: `tsc --noEmit` passed.
- **Not Executed**: Physical mobile device E2E and physical farm hardware E2E.
