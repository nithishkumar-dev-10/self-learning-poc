import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const BACKEND_ORIGIN = "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/health": { target: BACKEND_ORIGIN, changeOrigin: true },
      "/chat": { target: BACKEND_ORIGIN, changeOrigin: true },
      "/chat-auto": { target: BACKEND_ORIGIN, changeOrigin: true },
      "/learn": { target: BACKEND_ORIGIN, changeOrigin: true },
      "/kb": { target: BACKEND_ORIGIN, changeOrigin: true },
      "/log": { target: BACKEND_ORIGIN, changeOrigin: true },
      "/pending": { target: BACKEND_ORIGIN, changeOrigin: true },
    },
  },
});
