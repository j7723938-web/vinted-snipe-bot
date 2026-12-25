import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

// In production, nginx proxies /api and /api/ws/* to the backend container
// (see docker/nginx.conf). In local dev (`npm run dev`), this does the same
// job so the frontend can just call relative "/api/..." URLs either way.
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: { "@": path.resolve(__dirname, "./src") },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
        ws: true,
      },
    },
  },
});
