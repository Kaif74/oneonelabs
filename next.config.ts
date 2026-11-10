import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  output: "standalone",
  distDir: process.env.ONEONE_NEXT_DIST_DIR ?? ".next",
  // Local development only; production Caddy forwards HTTP and WebSocket traffic.
  async rewrites() {
    const api = process.env.ONEONE_API_URL ?? "http://127.0.0.1:8000/api/v1";
    return [{ source: "/api/v1/:path*", destination: `${api}/:path*` }];
  },
};

export default nextConfig;
