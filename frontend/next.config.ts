import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The Playwright suite builds into its own directory (playwright.config.ts)
  // so a `.next` compiled against another API URL is never reused.
  ...(process.env.NEXT_DIST_DIR ? { distDir: process.env.NEXT_DIST_DIR } : {}),
};

export default nextConfig;
