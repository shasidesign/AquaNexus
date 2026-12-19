# Release Checklist

- [x] Backend tests passing (`139/139`, including Level 5 security & Level 6 validation).
- [x] ML tests passing (`46/46`).
- [x] Web tests (`17/17`), `tsc -b`, `oxlint`, and `vite build` passing (`0` prod npm advisories).
- [x] Mobile `tsc --noEmit` passing (`app.json` verified; `expo-secure-store` configured).
- [x] TimescaleDB migrations through `0008_security_hardening` verified.
- [x] TimescaleDB backup + SHA-256 + disposable restore verified.
- [x] Docker Compose security hardening (`no-new-privileges:true`, resource limits, internal `backend` network) and Caddy `404` blocks on `/internal/mqtt/*` and `/metrics` verified.
- [x] EMQX TLS 1.3 listener (`8883`) handshake verified locally.
- [x] `.github/workflows/deploy.yml` updated to back up DB and deploy all 9 services.
- [ ] Real domain, DNS, and publicly trusted HTTPS/MQTT certificates provisioned.
- [ ] Commercial EMQX license attached for hosted multi-tenant use.
- [ ] Physical farm sensors/gateway validated end-to-end.
- [ ] Live SMTP & Expo Push provider delivery verified.
- [ ] Mobile npm transitive advisories reviewed/patched prior to store submission.
