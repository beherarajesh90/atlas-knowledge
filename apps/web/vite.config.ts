import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The dev server proxies API calls so the browser sees one origin and the API needs no CORS.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
