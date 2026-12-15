import type { NextConfig } from "next";

const config: NextConfig = {
  turbopack: { root: __dirname },
  async rewrites() {
    const origin =
      process.env.PLANNER_API_ORIGIN ??
      (process.env.NODE_ENV === "development" ? "http://127.0.0.1:8000" : undefined);

    return origin ? [{ source: "/api/:path*", destination: origin + "/api/:path*" }] : [];
  },
};

export default config;
