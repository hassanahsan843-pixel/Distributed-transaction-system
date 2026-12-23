// Generates TypeScript types from every API contract.
import { execFileSync } from "node:child_process";
import { readdirSync } from "node:fs";

const contracts = new URL("../../../shared/api-contracts/", import.meta.url).pathname;
for (const file of readdirSync(contracts)) {
  if (!file.endsWith(".yaml") || file === "common.yaml") continue;
  const target = `src/generated/${file.replace(".yaml", ".ts")}`;
  execFileSync("node_modules/.bin/openapi-typescript", [contracts + file, "-o", target], {
    stdio: "inherit",
  });
}
