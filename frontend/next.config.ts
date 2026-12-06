import type { NextConfig } from "next";

/**
 * The backend is reached through a same-origin `/api/*` proxy so the browser
 * never needs to know the backend host (PRD §7). BACKEND_URL is baked at
 * build time (Docker build-arg) because Next rewrites live in the build
 * manifest; `next dev` picks up the local default or the shell's env.
 */
const backendUrl = process.env.BACKEND_URL || "http://localhost:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${backendUrl}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
