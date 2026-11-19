// One constant arrival rate for DURATION_SECONDS, then prints the requests served and their latency.
// Environment: BASE_URL (required), RATE, DURATION_SECONDS, METHOD, REQUEST_PATH and BODY ("{id}" becomes a
// random integer from 1 to ITEM_COUNT), CONTENT_TYPE.
import http from 'k6/http';

const num = (name, fallback) => (__ENV[name] ? Number(__ENV[name]) : fallback);
const BASE_URL = __ENV.BASE_URL, RATE = num('RATE', 100), DURATION = num('DURATION_SECONDS', 30);
const ITEMS = num('ITEM_COUNT', 1000), METHOD = __ENV.METHOD || 'GET', PATH = __ENV.REQUEST_PATH || '/items/{id}';
const BODY = __ENV.BODY || null;

export const options = {
  scenarios: { steady: { executor: 'constant-arrival-rate', rate: RATE, timeUnit: '1s', duration: `${DURATION}s`,
                         preAllocatedVUs: 50, maxVUs: 1000 } },
  summaryTrendStats: ['med', 'p(95)'],
};

const fill = (text) => text.split('{id}').join(String(1 + Math.floor(Math.random() * ITEMS)));

export default function () {
  const params = { timeout: '5s', responseType: 'none' };
  if (BODY !== null) params.headers = { 'Content-Type': __ENV.CONTENT_TYPE || 'application/x-www-form-urlencoded' };
  http.request(METHOD, `${BASE_URL}${fill(PATH)}`, BODY === null ? null : fill(BODY), params);
}

export function handleSummary(data) {
  const m = (name, key) => (data.metrics[name] && data.metrics[name].values[key] !== undefined
    ? data.metrics[name].values[key] : null);
  const result = { rate: RATE, duration_seconds: DURATION, requests: m('http_reqs', 'count'),
                   failed_ratio: m('http_req_failed', 'rate'), p50_ms: m('http_req_duration', 'med'),
                   p95_ms: m('http_req_duration', 'p(95)'), dropped: m('dropped_iterations', 'count') || 0 };
  return { stdout: `STEADY_RESULT ${JSON.stringify(result)}\n` };
}
