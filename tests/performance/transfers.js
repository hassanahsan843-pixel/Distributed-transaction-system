// New transfers at a fixed arrival rate, one step after the other. A slow system does not slow the arrivals down.
import http from "k6/http";
import { Counter } from "k6/metrics";

const people = JSON.parse(open("/work/people.json"));
const rates = __ENV.RATES.split(",").map(Number);
const seconds = Number(__ENV.SECONDS);
const accepted = new Counter("accepted");

const scenarios = {}, thresholds = {};
rates.forEach((rate, index) => {
  const name = `rate_${rate}`;
  scenarios[name] = {
    executor: "constant-arrival-rate", rate, timeUnit: "1s", duration: `${seconds}s`,
    startTime: `${index * (seconds + 5)}s`, preAllocatedVUs: Math.min(rate, 200), maxVUs: 400,
    env: { STEP: name },
  };
  // Thresholds that always hold: they make k6 report each step on its own
  thresholds[`http_req_duration{scenario:${name}}`] = ["max>=0"];
  thresholds[`accepted{scenario:${name}}`] = ["count>=0"];
  thresholds[`dropped_iterations{scenario:${name}}`] = ["count>=0"];
});
export const options = { scenarios, thresholds, summaryTrendStats: ["med", "p(95)", "p(99)"], discardResponseBodies: true };

export default function () {
  const from = Math.floor(Math.random() * people.length);
  const to = (from + 1 + Math.floor(Math.random() * (people.length - 1))) % people.length;
  const body = JSON.stringify({
    source_account_id: people[from].account, destination_account_id: people[to].account,
    amount: "1.00", currency: "USD", description: __ENV.STEP,
  });
  const key = `${__ENV.STEP}-${__VU}-${__ITER}-${Date.now()}`;
  const response = http.post("http://transaction:8000/api/v1/transactions", body, {
    headers: { Authorization: people[from].token, "Content-Type": "application/json", "Idempotency-Key": key },
  });
  accepted.add(response.status === 202 ? 1 : 0);
}

export function handleSummary(data) {
  return { "/work/k6.json": JSON.stringify(data.metrics) };
}
