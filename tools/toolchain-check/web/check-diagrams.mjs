// Parses every Mermaid diagram in the documentation.
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { JSDOM } from "jsdom";

const { window } = new JSDOM("<body></body>");
globalThis.window = window;
globalThis.document = window.document;
const { default: mermaid } = await import("mermaid");

const docs = new URL("../../../docs/", import.meta.url).pathname;
let count = 0;
let failed = 0;
for (const name of readdirSync(docs, { recursive: true })) {
  if (!name.endsWith(".md")) continue;
  for (const [, code] of readFileSync(join(docs, name), "utf8").matchAll(/```mermaid\n([\s\S]*?)```/g)) {
    count += 1;
    try {
      await mermaid.parse(code);
    } catch (error) {
      failed += 1;
      console.error(`${name}: ${error.message}`);
    }
  }
}
console.log(`${count} diagrams, ${failed} invalid`);
process.exit(failed || !count ? 1 : 0);
