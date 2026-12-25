// The load shapes of Blueprint 9.3. PROFILE names one, SCALE makes all its rates smaller or larger, and
// TIME does the same with its duration. Arrivals are fixed, so a slow system does not make the test easier.
import http from "k6/http";
import exec from "k6/execution";
import { Counter, Trend } from "k6/metrics";
import { SharedArray } from "k6/data";

// Reading an element copies it, so this one holds only what is small. With everybody in it, k6 ran out of memory
const world = new SharedArray("world", () => { const { at, password, origin } = JSON.parse(open("/work/load.json")); return [{ at, password, origin }]; });
const people = new SharedArray("people", () => JSON.parse(open("/work/load.json")).people);
const accounts = new SharedArray("accounts", () => JSON.parse(open("/work/load.json")).accounts);
const SITE = __ENV.SITE || "http://gateway:8080";
const [SCALE, TIME, LABEL, MOST] = [Number(__ENV.SCALE || 1), Number(__ENV.TIME || 1), __ENV.LABEL, Number(__ENV.USERS || 400)];
const ALL = Math.min(MOST, people.length); // two virtual users with the same person would end each other's session
const rate = (n) => Math.max(1, Math.round(n * SCALE));
const long = (seconds) => `${Math.max(1, Math.round(seconds * TIME))}s`;
const room = { preAllocatedVUs: Math.min(100, MOST), maxVUs: MOST, timeUnit: "1s" };
const steady = (perSecond, seconds) => ({ executor: "constant-arrival-rate", rate: rate(perSecond), duration: long(seconds), ...room });
const rising = (startRate, stages) => ({ executor: "ramping-arrival-rate", startRate: rate(startRate), stages: stages.map(([target, seconds]) => ({ target: rate(target), duration: long(seconds) })), ...room });

const PROFILES = {
  constant: { load: steady(500, 600) },
  ramp: { load: rising(1, [[1000, 900]]) },
  spike: { load: rising(100, [[100, 60], [1000, 1], [1000, 60], [100, 1], [100, 60]]) },
  // Everybody at the same moment, five times
  burst: Object.fromEntries([0, 1, 2, 3, 4].map((n) => [`burst_${n}`, { executor: "per-vu-iterations", vus: rate(1000), iterations: 1, startTime: `${n * 30}s`, maxDuration: "30s" }])),
  soak: { load: steady(150, 4 * 3600) },
  retry: { load: { ...steady(150, 600), exec: "retry" } },
  hot: { load: { ...steady(150, 600), exec: "hot" } },
  // All virtual users from the start. The people of one that never starts would send nothing
  mixed: { load: { ...steady(150, 3600), preAllocatedVUs: ALL, maxVUs: ALL, exec: "mixed" } },
};
if (!PROFILES[__ENV.PROFILE]) throw new Error(`PROFILE must be one of ${Object.keys(PROFILES).join(", ")}`);
export const options = {
  scenarios: PROFILES[__ENV.PROFILE], discardResponseBodies: true,
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
};

const active = new Counter("people_active");
const answers = Object.fromEntries(["202", "200", "401", "429", "503", "0", "other"].map((c) => [c, new Counter(`answers_${c}`)]));
const transferTime = new Trend("transfer_ms"), readTime = new Trend("read_ms"), wrong = new Counter("wrong_repeats"), renewed = new Counter("answers_renewed"), notRenewed = new Counter("answers_not_renewed");
const count = (response) => { (answers[response.status] || answers.other).add(1); return response; };

// Each virtual user speaks for a few people and remembers their tokens, because a token lives 10 minutes
let mine, sum;
const tokens = {};
function sender() {
  if (!mine) {
    mine = [];
    for (let i = (__VU - 1) % people.length; i < people.length; i += MOST) mine.push(i);
    sum = mine.reduce((total, i) => total + people[i].weight, 0);
  }
  let left = Math.random() * sum;
  return mine.find((i) => (left -= people[i].weight) <= 0) ?? mine[0];
}
function headers(index) {
  const person = people[index];
  if (!tokens[index]) active.add(1);
  const known = tokens[index] || (tokens[index] = { value: person.token, refresh: person.refresh, at: world[0].at });
  if (Date.now() - known.at > 8 * 60_000) {
    // Like our pages do: with the refresh cookie, and with the password only when the session has ended
    let answer = http.post(`${SITE}/api/v1/auth/refresh`, null, { headers: { Cookie: `dtps_refresh=${known.refresh}`, Origin: world[0].origin }, responseType: "text", jar: new http.CookieJar() });
    if (answer.status === 401) {
      answer = http.post(`${SITE}/api/v1/auth/login`, JSON.stringify({ email: person.email, password: world[0].password }), { headers: { "Content-Type": "application/json" }, responseType: "text", jar: new http.CookieJar() });
    }
    (answer.status === 200 ? renewed : notRenewed).add(1);
    if (answer.status === 200) Object.assign(known, { value: `Bearer ${answer.json().access_token}`, refresh: answer.cookies.dtps_refresh[0].value, at: Date.now() });
  }
  return { Authorization: known.value, "Content-Type": "application/json" };
}
const pick = (list) => list[Math.floor(Math.random() * list.length)];
// These measure speed. With realistic amounts, people run out of money after a while, and a refusal is less work than
// a transfer, so a later run would look faster than an earlier one
const SPEED = __ENV.PROFILE !== "mixed";
function amount(person) {
  if (SPEED) return (0.01 + Math.random() * 0.04).toFixed(2); // enough for hours
  const normal = Math.sqrt(-2 * Math.log(1 - Math.random())) * Math.cos(2 * Math.PI * Math.random());
  // These people pay in an hour as often as others in weeks, and nobody pays them a salary. With usual amounts, 84% of the
  // transfers were refused for lack of money. So most amounts are a twentieth, and one in fifty is a usual one
  const share = Math.random() < 0.02 ? 1 : 0.05;
  return Math.min(4999, Math.max(0.5, share * person.median * Math.exp(person.spread * normal))).toFixed(2);
}
function order(index, target, body) {
  const person = people[index];
  let to = target || (Math.random() < 0.96 ? pick(person.to) : pick(accounts));
  if (to === person.account) to = accounts[0] === to ? accounts[1] : accounts[0];
  const key = `${LABEL}-${__VU}-${exec.scenario.name}-${exec.scenario.iterationInInstance}`;
  return ["POST", `${SITE}/api/v1/transactions`,
    JSON.stringify({ source_account_id: person.account, destination_account_id: to, amount: amount(person), currency: "USD", description: LABEL }),
    { headers: { ...headers(index), "Idempotency-Key": key }, tags: { name: "transfer" }, ...body }];
}
let told = 0;
function send(target) {
  const response = count(http.request(...order(sender(), target, { responseType: "text" })));
  // Why was it refused? The first few of each virtual user are enough
  if (response.status !== 202 && told++ < 3) console.warn(`refused ${response.status} after ${Math.round(response.timings.duration)} ms: ${response.body ? (response.json("title") || response.body.slice(0, 80)) : response.error}`);
  transferTime.add(response.timings.duration);
}

export default function () { send(); }

/** 30% of the requests come 2 to 6 times with the same key, as from a client that lost the answer. */
export function retry() {
  const request = order(sender(), undefined, { responseType: "text" });
  const times = Math.random() < 0.3 ? 2 + Math.floor(Math.random() * 5) : 1;
  const responses = http.batch(Array(times).fill(request)).map(count);
  responses.forEach((r) => transferTime.add(r.timings.duration));
  const ids = new Set(responses.filter((r) => r.status === 202).map((r) => r.json().id));
  if (ids.size > 1) wrong.add(1);
}

/** Half of all transfers go to the same 10 accounts, whose rows everybody wants to lock. */
export function hot() { send(Math.random() < 0.5 ? accounts[Math.floor(Math.random() * 10)] : undefined); }

/** People look more often than they pay. */
export function mixed() {
  if (Math.random() < 0.5) return send();
  const index = sender(), person = people[index];
  const path = pick([`/api/v1/accounts/${person.account}/balance`, "/api/v1/transactions?limit=25", `/api/v1/accounts/${person.account}/balance-history?limit=25`, "/api/v1/accounts"]);
  const response = count(http.get(SITE + path, { headers: headers(index), tags: { name: "read" } }));
  readTime.add(response.timings.duration);
}

export function handleSummary(data) { return { "/work/k6.json": JSON.stringify(data.metrics) }; }
