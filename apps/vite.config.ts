import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const here = import.meta.dirname;
const app = process.env.APP ?? "customer";

// One application for each run: APP=customer, admin or operations
export default defineConfig({
  root: process.env.VITEST ? here : `${here}/${app}-dashboard`,
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@shared": `${here}/shared` } },
  build: { outDir: `${process.env.OUT ?? `${here}/dist`}/${app}`, emptyOutDir: true, assetsInlineLimit: 0 },
  test: { environment: "jsdom", include: ["tests/**/*.test.{ts,tsx}"], environmentOptions: { jsdom: { url: "http://localhost:8080/" } } },
});
