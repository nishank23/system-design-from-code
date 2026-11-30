# Four Gunicorn workers. A pool of ten per worker. How many database connections can this route actually use at once?

```dockerfile
CMD ["gunicorn", "--workers", "4", "--bind", "0.0.0.0:8000", "app.main:app"]
```

```python
# app/db.py
engine = create_engine(os.environ["DATABASE_URL"], pool_size=10, max_overflow=0)

# app/main.py, inside the request handler
with engine.connect() as conn:
    row = conn.execute(text("SELECT id, name FROM items WHERE id = :id"), {"id": item_id}).first()
```

**Four simultaneous checkouts.** On one replica, four synchronous workers can serve four requests at once. Each holds one connection until the query finishes. Changing ten slots to twenty-five would give each worker more empty slots.

The checked demo card reads:

```text
## Decision: measure first
- **Why:** request worker capacity has a modeled limit of 1600 rps to 6349 rps. The target is 2000 rps. At 1.4 ms/request, 4 workers reach 70% utilization. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 1 × 1 + 0 = 1 (4 simultaneous across all workers). A larger pool cannot serve another caller. `Dockerfile:6` sets `"--workers", "4"`.
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** mean hold time for request worker capacity from worker request start and finish times over the peak hour. Above 1.4 ms, measure pre-dispatch queue delay versus downstream wait, with CPU and database headroom for request worker capacity before choosing a change.
- **Next limit after this:** unknown
```

From the repository root, with Python 3.9 or later:

```sh
python3 system-design-from-code/scripts/card_run.py --demo
```

Both the synchronous and threaded examples print `checks: pass (0 failures)`.

## Show HN

**Show HN: A checked answer to “What breaks first at 10× traffic?”**

Four Gunicorn workers. A pool of ten per worker. How many database connections can this route actually use at once?

```python
# Gunicorn starts with --workers 4 and its default synchronous worker.
engine = create_engine(os.environ["DATABASE_URL"], pool_size=10, max_overflow=0)
# In the Flask handler:
with engine.connect() as conn:
    row = conn.execute(text("SELECT id, name FROM items WHERE id = :id"), {"id": item_id}).first()
```

Four. Each worker serves one request at a time, and each request holds one checkout. Raising the pool to 25 would still leave this route at four.

I built a coding-agent skill to answer “What breaks first as traffic grows?” It reads the handler and deployment settings, calculates the limit and prints a checked decision card. Here it says **measure first**. At the demo target of 2,000 requests/s, four workers reach 70% utilization at 1.4 ms/request. Measure mean worker time over the peak hour before changing capacity. A second card shows the threaded case where ten occupied slots and forty waiting callers support a pool increase.

```sh
python3 system-design-from-code/scripts/card_run.py --demo
```

Try it on a repo you know and share the decision you would challenge.

## LinkedIn

Four Gunicorn workers. A pool of ten per worker. How many database connections can this route actually use at once?

The process starts with `gunicorn --workers 4`. SQLAlchemy has `pool_size=10, max_overflow=0`. Every request enters one `with engine.connect() as conn:` block.

**Four.** With synchronous workers, there are four callers for forty configured slots.

I used this route to test a capacity-planning skill. Its checked card says **measure first**. At 2,000 requests/s, does mean worker time exceed 1.4 ms during the peak hour? That's the point where four workers reach 70% utilization.

A redacted challenge could be as short as “Our background executor also borrows from that pool. I’d check peak waiters per process before ruling out the pool.”

From the checkout:

```sh
python3 system-design-from-code/scripts/card_run.py --demo
```

Try it on a repo you know and share the decision you would challenge.

## 20-second terminal demo

Use the existing [terminal GIF](demo.gif) for the post preview. For a live take, start at the checkout root with the commands pretyped. The timecodes are a script.

| Time | Terminal | Voice or caption |
|---|---|---|
| 0–5 s | Show the matching lines from the worker command, pool config and handler (command below). | “Four Gunicorn workers. A pool of ten per worker. How many database connections can this route actually use at once?” |
| 5–8 s | Hold on `--workers` and `with engine.connect()`. | “Four. One active request and one checkout per synchronous worker.” |
| 8–13 s | Run the demo command below. Hold the first card in view. | “Measure first. At two thousand requests a second, check whether worker time exceeds 1.4 milliseconds.” |
| 13–16 s | Scroll to the two checker results. | “The threaded card shows when a larger pool helps.” |
| 16–20 s | Hold the final caption. | “Try it on a repo you know and share the decision you would challenge.” |

```sh
grep -nE -- '--workers|pool_size=|with engine.connect' tests/fixtures/docker_postgres/repo/Dockerfile tests/fixtures/docker_postgres/repo/app/{db,main}.py
python3 system-design-from-code/scripts/card_run.py --demo
```

## GitHub metadata

**Description:** Answer “What breaks first at 10× traffic?” with a checked capacity decision from your service's code, configuration and measurements.

**Topics:** `capacity-planning`, `system-design`, `site-reliability-engineering`, `performance-engineering`, `developer-tools`, `agent-skills`

**Release decision:** The owner decides repository visibility and publication date. Confirm the public checkout contains the corrected demo before posting. These are drafts.

## Redacted sharing example

Illustrative only. “A Python API. Card: measure peak worker time before raising the pool. I would challenge the four-caller assumption: a background executor also uses this engine. I'd compare active checkouts and waiters per process during the same peak window.” This preserves the decision, disputed assumption and deciding observation. Omit repository and customer names, internal paths and URLs, credentials, query payloads and raw traces.

## First seven days

Start day 1 on the owner's publication date. For each voluntary report, record day, anonymous project ID, whether the user saw both passing demo checks, whether they tried an external repo, whether they offered a card excerpt, and the recommendation they corrected with evidence. Deduplicate repeat reports of the same reproduction, repo, card or correction. An anonymous project label suffices for a private repo. Record stars as a separate end-of-day count and capture the starting count at release. The blank cells await observations. Record zero only after checking that day’s reports. Count a challenge as a correction once the developer identifies the evidence and the recommendation that changes.

| Day | User-reported demo successes | Distinct external repos tried (cumulative) | Cards voluntarily shared | Recommendations corrected | Stars (end of day) |
|---|---|---|---|---|---|
| 1 | | | | | |
| 2 | | | | | |
| 3 | | | | | |
| 4 | | | | | |
| 5 | | | | | |
| 6 | | | | | |
| 7 | | | | | |

## Follow-up post · awaiting a reproduced participant case

Use one short case from the [session log and regression protocol](readme-usability.md#first-reproducible-disagreement). No participant case has qualified yet. Once the engineer approves the redacted text and the owner authorizes publication, use the following three sentences as the post. Replace each bracket with an observed fact and link the regression.

> The first card advised [original decision] because [cited assumption or setting]. The engineer challenged it because [what they knew about this service]. With [specific evidence, including units and window where applicable], the checked card says [new decision and practical effect].

**Closing line for public copy**

Try it on a repo you know and share the decision you would challenge.
