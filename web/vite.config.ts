import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const apiProxyTarget = process.env.VITE_API_PROXY_TARGET ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/v1": apiProxyTarget,
      "/healthz": apiProxyTarget,
    },
  },
  test: {
    environment: "jsdom",
    css: true,
  },
});
