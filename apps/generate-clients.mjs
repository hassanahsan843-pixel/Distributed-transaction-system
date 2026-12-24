// Generates the types of the API client from the contracts, so that a changed contract breaks the build.
import { mkdirSync, readdirSync, writeFileSync } from "node:fs";
import openapiTS, { astToString } from "openapi-typescript";

const contracts = new URL("../shared/api-contracts/", import.meta.url);
const names = readdirSync(contracts).filter((f) => f.endsWith(".yaml") && f !== "common.yaml").map((f) => f.replace(".yaml", ""));
mkdirSync(new URL("shared/api-client/generated/", import.meta.url), { recursive: true });
for (const name of names) {
  const ast = await openapiTS(new URL(`${name}.yaml`, contracts));
  writeFileSync(new URL(`shared/api-client/generated/${name}.ts`, import.meta.url), astToString(ast));
}
