/** The access token lives only in this variable. The refresh token is a cookie that no script can read. */
let token: string | null = null;
let refreshing: Promise<boolean> | null = null;
const listeners = new Set<() => void>();

export function setToken(value: string | null): void {
  const ended = token !== null && value === null;
  token = value;
  if (ended) for (const listener of listeners) listener();
}

export function onSignedOut(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * Several requests that fail together lead to one refresh. False means that there is no session any more.
 * Throws when the server cannot answer, because that says nothing about the session.
 */
export function refresh(): Promise<boolean> {
  refreshing ??= (async () => {
    const answer = await fetch("/api/v1/auth/refresh", { method: "POST" });
    if (answer.ok) {
      setToken(((await answer.json()) as { access_token: string }).access_token);
      return true;
    }
    if (answer.status !== 401 && answer.status !== 403) throw new Error("The session could not be renewed");
    setToken(null);
    return false;
  })().finally(() => {
    refreshing = null;
  });
  return refreshing;
}

/** Sends the request with the token, and once more after a refresh if the token has expired. */
export async function authorised(request: Request): Promise<Response> {
  const again = request.clone();
  const used = token;
  if (used) request.headers.set("Authorization", `Bearer ${used}`);
  const answer = await fetch(request);
  if (answer.status !== 401 || !used) return answer;
  // Another request may have renewed the token meanwhile
  if (token === used && !(await refresh())) return answer;
  if (token) again.headers.set("Authorization", `Bearer ${token}`);
  return fetch(again);
}
