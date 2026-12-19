# Remaining Work Execution Report (Phase 8)

## Completed Locally
- Audited `mobile/` npm advisories with `npm audit fix --dry-run` (avoided unverified 52-package Expo/Metro churn; preserved working lockfile and passing `tsc --noEmit`). See [`mobile-security-review.md`](mobile-security-review.md).
- Executed non-destructive live smoke checks against `http://127.0.0.1:8000` and `https://localhost` (`health=200`, `openapi=200`, `unauth_ponds=401`, `bad_login=401`, `caddy_health=200`, `caddy_mqtt_block=404`, `caddy_metrics_block=404`). See [`end-to-end-validation.md`](end-to-end-validation.md).
- Created [`hardware-readiness-checklist.md`](hardware-readiness-checklist.md), [`cloud-deployment-readiness.md`](cloud-deployment-readiness.md), and [`real-farm-pilot-plan.md`](real-farm-pilot-plan.md).
- Executed Phase 8 Task 2 real-browser Playwright E2E (`10/10` passed in `42.9s` against isolated SQLite). See [`end-to-end-validation.md`](end-to-end-validation.md).
- Executed Phase 8 Task 3 external integration & production config audit with new unit tests in [`backend/tests/test_external_integrations.py`](../backend/tests/test_external_integrations.py). See [`external-integrations.md`](external-integrations.md).
- Preserved all existing source files, uncommitted changes, database records (`1` user, `2` orgs, `1` farm, `3` ponds, `4032` readings), and Docker volumes untouched.

## External Actions Requiring Owner Authorization
1. Provision cloud VM, domain, DNS records, and trusted TLS certificates.
2. Attach commercial EMQX license (`EMQX_LICENSE_FILE`) for hosted multi-tenant use.
3. Supply SMTP / Expo Push credentials for live external notifications.
4. Connect physical water-quality probes and edge gateway for the real-farm pilot.
5. Approve any `mobile/` Expo/Metro dependency upgrades and app-store submissions.
