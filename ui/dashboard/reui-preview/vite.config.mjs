import { defineConfig } from "vite";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  base: "./",
  plugins: [tailwindcss()],
  build: { rollupOptions: { input: ["index.html", "fixture-preview.html"] } },
  server: { host: "127.0.0.1" },
  preview: { host: "127.0.0.1" },
});
