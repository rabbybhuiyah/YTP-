import type { NextConfig } from "next";

// The dashboard talks to the API through /api on its own origin, so the
// session cookie is first-party and no CORS setup is needed.
const API_URL = process.env.API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/:path*` }];
  },
};

export default nextConfig;
