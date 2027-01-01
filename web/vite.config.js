import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 舊站用 5174～5177、8000、8001，沿線網站用 4189；這裡固定用 5280，被占用就直接報錯，不自動換埠。
const server = { host: "127.0.0.1", port: 5280, strictPort: true };

export default defineConfig({
  plugins: [react()],
  server,
  preview: server,
  // 輸出放 site：2026-12-29 起改名，舊的 dist 留給還開著的舊程式
  build: { outDir: "site_v3", chunkSizeWarningLimit: 900 },
});
