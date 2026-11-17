// Raises the arrival rate in equal steps until a step breaks, then stops and prints the rate it broke at.
// A step breaks when its p95 latency passes P95_MS, more than ERROR_RATE of its requests fail, k6 had to drop
// arrivals because the target could not answer fast enough, or (with PROBE_PATH) the JSON field PROBE_FIELD
// read from PROBE_PATH at the end of the step passes PROBE_LIMIT. The break point is the rate of the first
// step that breaks. Environment: BASE_URL (required), METHOD, REQUEST_PATH and BODY ("{id}" becomes a random
// integer from 1 to ITEM_COUNT), CONTENT_TYPE, START_RATE, STEP_RATE, MAX_RATE, STEP_SECONDS, WARMUP_SECONDS,
// P95_MS, ERROR_RATE, PROBE_PATH, PROBE_FIELD, PROBE_LIMIT. Rates are requests per second.
import http from 'k6/http';
import { Trend } from 'k6/metrics';

const BASE_URL = __ENV.BASE_URL;
const num = (name, fallback) => (__ENV[name] ? Number(__ENV[name]) : fallback);
const START = num('START_RATE', 100), STEP = num('STEP_RATE', 100), MAX = num('MAX_RATE', 2000);
const STEP_SECONDS = num('STEP_SECONDS', 10), WARMUP = num('WARMUP_SECONDS', 10);
const P95_MS = num('P95_MS', 500), ERROR_RATE = num('ERROR_RATE', 0.01), ITEMS = num('ITEM_COUNT', 1000);
const METHOD = __ENV.METHOD || 'GET', PATH = __ENV.REQUEST_PATH || '/items/{id}', BODY = __ENV.BODY || null;
const PROBE_PATH = __ENV.PROBE_PATH || '', PROBE_FIELD = __ENV.PROBE_FIELD || '', PROBE_LIMIT = num('PROBE_LIMIT', 0);
const probeValue = new Trend('probe_value');

const steps = [];
for (let rate = START; rate <= MAX; rate += STEP) steps.push(rate);

const scenarios = {
  warmup: {
    executor: 'constant-arrival-rate', rate: START, timeUnit: '1s', duration: `${WARMUP}s`,
    preAllocatedVUs: 50, maxVUs: 500, tags: { step: '0' },
  },
};
const thresholds = {};
steps.forEach((rate, i) => {
  const n = String(i + 1);
  scenarios[`step_${n}`] = {
    executor: 'constant-arrival-rate', rate, timeUnit: '1s', duration: `${STEP_SECONDS}s`,
    startTime: `${WARMUP + i * STEP_SECONDS}s`, preAllocatedVUs: 50, maxVUs: 1000, tags: { step: n },
  };
  thresholds[`http_req_duration{step:${n}}`] = [{ threshold: `p(95)<${P95_MS}`, abortOnFail: true, delayAbortEval: '2s' }];
  thresholds[`http_req_failed{step:${n}}`] = [{ threshold: `rate<${ERROR_RATE}`, abortOnFail: true, delayAbortEval: '2s' }];
  thresholds[`dropped_iterations{step:${n}}`] = ['count>=0'];
  if (PROBE_PATH) {
    scenarios[`probe_${n}`] = {
      executor: 'per-vu-iterations', vus: 1, iterations: 1, exec: 'probe', maxDuration: '5s',
      startTime: `${WARMUP + (i + 1) * STEP_SECONDS - 1}s`, tags: { pstep: n },
    };
    thresholds[`probe_value{pstep:${n}}`] = [{ threshold: `max<=${PROBE_LIMIT}`, abortOnFail: true }];
  }
});

export const options = { scenarios, thresholds, summaryTrendStats: ['avg', 'p(95)', 'max'] };

const fill = (text) => text.split('{id}').join(String(1 + Math.floor(Math.random() * ITEMS)));

export default function () {
  const params = { timeout: '5s', responseType: 'none' };
  if (BODY !== null) params.headers = { 'Content-Type': __ENV.CONTENT_TYPE || 'application/x-www-form-urlencoded' };
  http.request(METHOD, `${BASE_URL}${fill(PATH)}`, BODY === null ? null : fill(BODY), params);
}

export function probe() {
  const res = http.get(`${BASE_URL}${PROBE_PATH}`, { timeout: '4s', tags: { name: 'probe' } });
  const value = res.status === 200 ? Number(res.json(PROBE_FIELD)) : NaN;
  probeValue.add(Number.isFinite(value) ? value : 1e9);  // an unreadable probe counts as a break
}

export function handleSummary(data) {
  const value = (name, key, fallback) => {
    const metric = data.metrics[name];
    return metric && metric.values && metric.values[key] !== undefined ? metric.values[key] : fallback;
  };
  const rows = [];
  let breakRate = null;
  for (let i = 0; i < steps.length; i++) {
    const n = String(i + 1);
    const p95 = value(`http_req_duration{step:${n}}`, 'p(95)', null);
    if (p95 === null) break; // the step never ran: an earlier one broke and stopped the test
    const failed = value(`http_req_failed{step:${n}}`, 'rate', 0);
    const dropped = value(`dropped_iterations{step:${n}}`, 'count', 0);
    const probed = PROBE_PATH ? value(`probe_value{pstep:${n}}`, 'max', null) : null;
    const broke = p95 > P95_MS || failed > ERROR_RATE || dropped > 0 || (probed !== null && probed > PROBE_LIMIT);
    rows.push({ step: i + 1, rate: steps[i], p95_ms: Math.round(p95 * 10) / 10, failed_ratio: failed, dropped,
                probe: probed, broke });
    if (broke) { breakRate = steps[i]; break; }
  }
  const lastOk = rows.filter((r) => !r.broke).map((r) => r.rate).pop() || null;
  const result = { break_rate: breakRate, last_ok_rate: lastOk, max_rate: MAX, p95_limit_ms: P95_MS,
                   error_limit: ERROR_RATE, probe_limit: PROBE_PATH ? PROBE_LIMIT : null,
                   step_seconds: STEP_SECONDS, steps: rows };
  return { stdout: `CALIBRATION_RESULT ${JSON.stringify(result)}\n` };
}
