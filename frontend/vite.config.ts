import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: the API runs on 127.0.0.1:8765 (or LIFEVAULT_PORT if it fell back to another port);
// start it with LIFEVAULT_DEV_ORIGINS=http://127.0.0.1:5173
const apiPort = process.env.LIFEVAULT_PORT ?? "8765";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": { target: `http://127.0.0.1:${apiPort}`, changeOrigin: false } },
  },
  build: { sourcemap: false, target: "es2022" },
});
