# Mobile Security Review

Audited [`mobile/package.json`](../mobile/package.json) (`expo ^58.0.25`, `react-native 0.88.1`, `react 19.3.0`, `react-native-svg 15.16.0`) with `npm --prefix .\mobile audit --omit=dev` and `npm --prefix .\mobile audit fix --dry-run`.

| Package | Severity | Path / Nature | Status |
|---|---|---|---|
| `cross-spawn` `7.0.0–7.1.0` | Critical | Windows CLI/build-time process spawning (`7.0.6 → 7.1.2` via `npm audit fix`) | Deferred (no runtime exposure on device; `npm audit fix` churns 52 Expo/Metro packages) |
| `node-forge` `<=1.4.3` | Low | Transitive CLI/cert utility | Deferred (requires `npm audit fix` + full Expo rebuild) |
| `terser` `5.0.0–5.51.2` | Moderate | Build-time JS minifier sourcemap leak | Deferred (do not ship private sourcemaps in prod builds) |
| `minimatch` `7.0.0–11.0.7` | Moderate | `@expo/fingerprint` → `expo` | Deferred (`--force` downgrades `expo@52.0.49`) |
| `css-what` `2.0.0–8.0.0` | Moderate | `css-select` → `react-native-svg` | Deferred (`--force` downgrades `react-native-svg@10.0.0`) |

**Decision**: Preserved working `mobile/package-lock.json` (`npm --prefix .\mobile run typecheck` passes). Apply `npm audit fix` on a dedicated branch when a physical Android/iOS build runner is available to verify Metro/Expo compatibility.
