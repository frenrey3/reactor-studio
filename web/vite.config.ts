import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// El backend Python sirve web/dist en producción. En desarrollo, Vite corre en
// otro puerto y proxyza /api hacia el estudio local para conservar el mismo origen.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    port: 5173,
    strictPort: false,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8766",
        changeOrigin: true,
        // /api/events es un flujo SSE que no debe buffered.
        configure: (proxy) => {
          proxy.on("proxyRes", (proxyRes) => {
            if (proxyRes.headers["content-type"]?.includes("text/event-stream")) {
              proxyRes.headers["cache-control"] = "no-cache, no-transform";
            }
          });
        },
      },
    },
  },
});
