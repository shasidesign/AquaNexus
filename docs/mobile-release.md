# Mobile Release Guide

- **App configuration ([`mobile/app.json`](../mobile/app.json))**: Expo app `AquaSentinel` (`com.aquasentinel.app`, v`0.1.0`), `expo-secure-store` for bearer tokens, `expo-status-bar`.
- **Environment**: Set `EXPO_PUBLIC_API_URL=https://<SITE_ADDRESS>` for production builds (never embed backend secrets).
- **Checks verified**: `npm --prefix .\mobile run typecheck` passed (`tsc --noEmit`).
- **Dependency advisories**: `npm --prefix .\mobile audit --omit=dev` flagged 9 transitive advisories (`cross-spawn`, `node-forge`, `terser`, `minimatch`, `css-what`). Avoid `--force` upgrades (which downgrade Expo/react-native-svg); apply and test targeted compatible patches before store submission.
- **Store release**: Physical Android/iOS testing, push notification receipts, signing credentials, and Play Store / App Store submission are **NOT VERIFIED** (unauthorized/unavailable).
