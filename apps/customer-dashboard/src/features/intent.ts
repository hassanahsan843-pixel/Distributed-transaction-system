import { type api as Api, ApiError, data, type Schemas } from "@shared/api-client/index.ts";

/** One intended transfer. The key belongs to exactly these values (BR-06, Blueprint 11.3). */
export type Draft = { source: string; destination: string; recipient: string; amount: string; description: string };
export type Intent = Draft & { key: string; user: string; attempted?: boolean; transaction?: string };

const PLACE = "dtps.transfer";
const same = (a: Draft, b: Draft) => (["source", "destination", "amount", "description"] as const).every((k) => a[k] === b[k]);

/** Another person who signs in on this tab must not see it. */
export function current(user: string): Intent | null {
  try {
    const found = JSON.parse(sessionStorage.getItem(PLACE) ?? "null") as Intent | null;
    return found?.user === user ? found : null;
  } catch {
    return null;
  }
}

/** Called when the confirmation opens. Unchanged values keep their key, any change gets a new one. */
export function prepare(user: string, draft: Draft): Intent {
  const known = current(user);
  const intent = known && !known.transaction && same(known, draft) ? known : { ...draft, user, key: crypto.randomUUID() };
  sessionStorage.setItem(PLACE, JSON.stringify(intent));
  return intent;
}

export function forget(): void {
  sessionStorage.removeItem(PLACE);
}

let sending: { key: string; result: Promise<Schemas["Transaction"]> } | null = null;

/** Repeats with the same key until the server has given a definite answer. Two calls at once are one. */
export function send(api: typeof Api, intent: Intent, onUnclear: () => void, wait = (ms: number) => new Promise((r) => setTimeout(r, ms))): Promise<Schemas["Transaction"]> {
  if (sending?.key === intent.key) return sending.result;
  // From here on the transfer may exist. The page resumes it after a reload and does not let anybody edit it
  sessionStorage.setItem(PLACE, JSON.stringify({ ...intent, attempted: true }));
  const result = (async () => {
    for (let attempt = 0; ; attempt++) {
      try {
        const answer = await data(
          api.POST("/api/v1/transactions", {
            params: { header: { "Idempotency-Key": intent.key } },
            body: { source_account_id: intent.source, destination_account_id: intent.destination, amount: intent.amount, currency: "USD", ...(intent.description ? { description: intent.description } : {}) },
          }),
        );
        sessionStorage.setItem(PLACE, JSON.stringify({ ...intent, transaction: answer.id }));
        return answer;
      } catch (error) {
        if (!(error instanceof ApiError) || !error.unclear) {
          // A definite refusal ends this intention. An expired session does not
          if (error instanceof ApiError && error.status !== 401) forget();
          throw error;
        }
        onUnclear();
        await wait(Math.min(1000 * 2 ** attempt, 15000));
      }
    }
  })().finally(() => { sending = null; });
  sending = { key: intent.key, result };
  return result;
}
