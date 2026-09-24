import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Backend target. Override with VITE_BACKEND=http://host:port npm run dev when
// the backend runs on another demo device.
const BACKEND = process.env.VITE_BACKEND || "http://127.0.0.1:8001";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 4454,
    host: "0.0.0.0",
    // The launch script serves via the dev server bound to 0.0.0.0 for
    // LAN/hostname/tunnel access; Vite 6 otherwise 403s any non-localhost host.
    allowedHosts: true,
    proxy: {
      "/ws": {
        target: BACKEND,
        ws: true,
        changeOrigin: true,
      },
      "/health": BACKEND,
      "/reset": BACKEND,
      "/history": BACKEND,
      "/upload": BACKEND,
      "/agents": BACKEND,
      "/state": BACKEND,
      "/layout": BACKEND,
      "/sandboxes": BACKEND,
      "/approvals": BACKEND,
      "/query": BACKEND,
      "/archetypes": BACKEND,
      "/accessories": BACKEND,
      "/lobsters": BACKEND,
      "/skills": BACKEND,
      "/models": BACKEND,
      "/cluster": BACKEND,
      "/demo": BACKEND,
    },
  },
});
