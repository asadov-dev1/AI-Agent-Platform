// Bakes the deployed web origin into the packaged app (build/app-config.json).
// There is deliberately no default: a release build must name its server.
const fs = require('node:fs');
const path = require('node:path');
const { resolveAppUrl } = require('../app-url');

const url = resolveAppUrl(process.env.AI_AGENT_APP_URL, { allowInsecureLoopback: process.env.AI_AGENT_ALLOW_LOOPBACK === '1' });
fs.mkdirSync(path.join(__dirname, '..', 'build'), { recursive: true });
fs.writeFileSync(path.join(__dirname, '..', 'build', 'app-config.json'), JSON.stringify({ appUrl: url }, null, 2));
console.log(`app-config.json written for ${new URL(url).origin}`);
