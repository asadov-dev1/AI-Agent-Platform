// The shell loads the deployed web app. There is NO default server: the
// origin must come from AI_AGENT_APP_URL so a build can never point at a
// placeholder host. Plain http is accepted for loopback/emulator development
// only (AI_AGENT_ALLOW_LOOPBACK=1; 10.0.2.2 is the Android emulator's host).
const { resolveAppUrl } = require('../desktop/app-url');

const raw = process.env.AI_AGENT_APP_URL;
const devHost = raw && /^http:\/\/(10\.0\.2\.2|localhost|127\.0\.0\.1)(:|\/|$)/.test(raw);
const allowDev = process.env.AI_AGENT_ALLOW_LOOPBACK === '1' && devHost;
const url = allowDev ? raw.replace(/\/$/, '') : resolveAppUrl(raw);
const u = new URL(url);

/** @type {import('@capacitor/cli').CapacitorConfig} */
module.exports = {
  appId: 'com.aiagentplatform.app',
  appName: 'AI Agent Platform',
  webDir: 'www',
  server: {
    url,
    cleartext: u.protocol === 'http:',
    allowNavigation: [u.host],
  },
  plugins: { PushNotifications: { presentationOptions: ['badge', 'sound', 'alert'] } },
};
