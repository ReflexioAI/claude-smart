import type { NextConfig } from "next";
import path from "path";

// Keep the dashboard and its shared plugin scripts inside Turbopack's
// workspace. This also prevents npx installs from selecting the enclosing
// package-lock.json as their build root.
const nextConfig: NextConfig = {
  experimental: process.env.CI ? {} : { cpus: 4 },
  turbopack: {
    root: path.resolve(__dirname, ".."),
  },
};

export default nextConfig;
