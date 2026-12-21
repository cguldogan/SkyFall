import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8490",
      "/proxy": { target: "http://127.0.0.1:8490", ws: true },
      "/ws": { target: "ws://127.0.0.1:8490", ws: true },
      "/mcp": "http://127.0.0.1:8490",
    },
  },
});
