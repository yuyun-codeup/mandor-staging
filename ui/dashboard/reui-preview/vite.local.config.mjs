import { defineConfig } from "vite";
import tailwindcss from "@tailwindcss/vite";

// The operator application is a separate build: fixture JSON, preview
// selectors and example payloads are never part of this bundle.
export default defineConfig({
  base: "./",
  plugins: [tailwindcss()],
  build: { outDir: "dist-local", rollupOptions: { input: "local.html" } },
});
