# Scale report: ingest-lambda (sample)

Sample output for the fixture repo `tests/fixtures/terraform_lambda/repo` in the skill's source repository. The price page is an invented fixture on example.com, not a real vendor rate. Unreviewed: no independent review of the artifacts.

## For the owner

How many active users this system handles today is unknown: the code holds no user numbers, and the one measurement needed is how many people use it per day and how often each one sends data. What fails first is the database table that stores incoming events: above about 25 requests each second it starts refusing new data, so some events are lost or delayed. The first fix is to raise that table's write limit from 25 to 100, at about USD 37.50 more per month. Confidence is low: the traffic figure behind this estimate is assumed, and nothing here was tested under real load.

## 1. Outcome

- Configured (documented): one Lambda function writing to one provisioned DynamoDB table (`infra/main.tf:10-25`).
- First modeled failure: **DynamoDB write capacity at 25 rps** (12.5x relative to an assumed baseline of 2 rps).
- 10x has no headroom (80%); 100x fails (800%). Two steps reach 100x for USD +187.50 per month (modeled).
- Stop reason: `steps_exhausted`, plan complete. No target or budget was given.

## 2. Stage status

| Stage | Status | Artifact | Open work |
|---|---|---|---|
| 1. Code and infrastructure | complete | `architecture.md`, `infra-coverage.json`, `deployment.json` | Deployment unverified |
| 2. Traffic and data | partial | `model.json` baseline | No metrics in the repo; baseline is assumed |
| 3. Capacity | complete | `capacity.json` | Lambda hold time is theoretical |
| 4. Prices | complete | `prices.json`, `pages/` | 1 of 1 entry verified |
| 5. Plan | complete | `plan.json`, `checks.json` (pass, 0 failures) | Step 2 is conditional |

## 3. Current architecture

`handle` writes one item per request (`src/handler.py:9-11`) to table `events` (`infra/main.tf:21-25`). Configured intent only: deployment is `unverified` and monthly spend is `unknown`.

## 4. Infrastructure coverage

Infrastructure coverage: complete (computed by `check_artifacts.py`). 2 files discovered, 2 read in full: `infra/main.tf`, `infra/variables.tf`. No external references.

## 5. Load inputs

| Input | Value | Window | Status | Source |
|---|---|---|---|---|
| Request rate | 2 rps | peak, scenario | assumed | No production metrics in the repo |

Replace with: Lambda `Invocations` per second at peak over 14 days.

## 6. 1x/10x/100x

| Component | Limit (source) | 1x | 10x | 100x | Breaks at |
|---|---|---|---|---|---|
| DynamoDB write capacity | 25 write units (`infra/main.tf:22-25`) | 8% | 80% warn | 800% FAIL | 25 rps |
| Lambda reserved concurrency | 50 (`infra/main.tf:18`) | 0% | 5% | 48% | 416.7 arrivals/s |

Headroom threshold 70%. The Lambda limit assumes a 120 ms hold time (theoretical); confirm with a load test reading `ConcurrentExecutions`.

## 7. Immediate fixes

None demonstrated.

## 8. Ordered plan

| Step | Constraint | Change | Fixed monthly delta | Cumulative | Fixed total | Next bottleneck |
|---|---|---|---|---|---|---|
| 1. Raise write capacity to 100 | Table breaks at 25 rps | `infra/main.tf:25` `write_capacity = 100` | USD +37.50 | USD 37.50 | unknown | Table at 100 rps |
| 2. Raise write capacity to 400 (conditional: peak passes 70 rps) | Table breaks at 100 rps | `infra/main.tf:25` `write_capacity = 400` | USD +150.00 | USD 187.50 | unknown | Table at 400 rps |

After step 2, 100x runs at 50% (table) and 48% (Lambda). Verify each step with `WriteThrottleEvents` staying at 0 under a load test. Risk: paying for unused capacity; rollback: restore the previous `write_capacity`. Totals are unknown because current spend is unknown.

## 9. Prices

| ID | Region | Unit | Price | Fetched | Source | Status |
|---|---|---|---|---|---|---|
| `wcu-month` | us-east-1 | write unit per month | USD 0.50 | 2026-11-01T12:00:00Z | https://cloud.example.com/tables/pricing | verified against the saved page |

Quantities: step 1 adds 75 units (75 x USD 0.50 = USD 37.50); step 2 adds 300 (300 x USD 0.50 = USD 150.00). Subtotal covers write capacity only; no one-time work.

## 10. Unknowns

- Peak request rate and mean function duration: no metrics in the repo.
- Live deployment, region and current monthly spend.
- Item size: writes above 1 KB use more than one write unit each.
