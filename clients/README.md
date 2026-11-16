# Native clients

Both shells load the deployed Next.js web app (one codebase for UI, auth,
API client and sync) and inject a `window.aiAgentNative` bridge
(see `frontend/src/lib/platform/runtime.ts`): OS-protected refresh-token
storage, deep links (`aiagent://chat/12`), notifications/push.

## Desktop (Windows / macOS / Linux) — `clients/desktop`
    cd clients/desktop && npm install
    AI_AGENT_APP_URL=https://your-host npm start      # run
    npm run dist:linux | dist:win | dist:mac            # package (build each on its own OS or in CI)
Desktop notifications come from the sync feed (Electron has no Web Push).

## Mobile (Android / iOS) — `clients/mobile`
1. Set `server.url` / `allowNavigation` in `capacitor.config.json` to the deployed HTTPS origin.
2. `npm install && npm run add:android && npm run add:ios && npm run sync`
3. Android: add `google-services.json` (FCM); iOS: enable Push + add `aiagent` URL scheme in Xcode,
   and add an intent-filter / URL scheme for `aiagent://`. Build with Android Studio / Xcode (macOS required for iOS).
Native push tokens are registered with the backend (`/api/v1/devices`); server-side FCM/APNs
dispatch is NOT implemented yet (Web Push only).
