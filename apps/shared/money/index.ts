/** Money stays text or whole cents. It never becomes a JavaScript number. */
const INPUT = /^(0|[1-9]\d{0,11})(\.\d{1,2})?$/;

export function formatMoney(value: string, currency = "USD"): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(value as Intl.StringNumericLiteral);
}

/** What a person typed, as the API wants it, or null. */
export function parseMoney(text: string): string | null {
  const value = text.trim().replace(/^\$\s*/, "").replace(/,(?=\d{3}(\D|$))/g, "");
  if (!INPUT.test(value) || cents(value) === 0n) return null;
  const [whole, part = ""] = value.split(".");
  return `${whole}.${part.padEnd(2, "0")}`;
}

export function cents(value: string): bigint {
  const negative = value.startsWith("-");
  const [whole = "0", part = ""] = value.replace("-", "").split(".");
  const result = BigInt(whole) * 100n + BigInt(part.slice(0, 2).padEnd(2, "0"));
  return negative ? -result : result;
}

export function formatTime(value: string): string {
  return new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
}
