# Final Acceptance Matrix & Checklist

| Requirement | Status | Evidence |
|---|---|---|
| Levels 1–5 software & regression suites | **VERIFIED** | Backend `139/139` + ML `46/46` passed |
| Browser E2E, multi-tenancy, a11y & responsive viewports | **VERIFIED** | Playwright `10/10` passed (`42.9s`, disposable SQLite + real Chrome) |
| Web unit tests, typecheck, lint, build & prod audit | **VERIFIED** | Vitest `17/17`, `tsc -b`, `oxlint` (`0/0`), `vite build`, `npm audit` (`0` vulns) |
| External integration adapters & production config guards | **VERIFIED** | `test_external_integrations.py` `7/7` passed (`0.39s`) |
| Dataset replay & virtual sensor simulator | **VERIFIED** | `replay_dataset.py` (`IoTpond1.csv`, `631` rows) & `virtual_sensor_simulator.py` (`critical_water_alerts: 1`) |
| Local Docker runtime, Caddy headers & EMQX TLS 1.3 | **VERIFIED** | 9/9 Compose services `Up 2 hours` (8/8 healthy); `/metrics` & `/internal/mqtt/*` return `404`; TLS 1.3 handshake OK |
| Backup & TimescaleDB restore | **VERIFIED** | `infra/db/backup-and-verify.ps1 -VerifyRestore` passed (`0008_security_hardening`, `4032` readings) |
| Web production bundle audit | **VERIFIED** | 0 secrets in `web/dist`; `VITE_API_URL=https://<SITE_ADDRESS>` required at prod build time |
| Mobile TypeScript & security review | **PARTIALLY VERIFIED** | `tsc --noEmit` passed; 9 transitive CLI/build advisories deferred to avoid 52-package Expo/Metro churn |
| Staging / production cloud deployment & trusted HTTPS | **BLOCKED** | No authorized cloud VM, domain, DNS, or CA certificates |
| Commercial EMQX license | **BLOCKED** | Hosted multi-tenant license not provisioned |
| Live SMTP & Expo Push delivery | **NOT VERIFIED** | No external provider credentials or push device tokens |
| Physical sensors, gateway & real-farm pilot | **NOT VERIFIED** | No physical probes or farm access available |

**Overall Decision**: `AQUANEXUS PRODUCTION-READY, EXTERNAL VALIDATION PENDING`
