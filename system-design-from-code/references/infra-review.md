# Infrastructure review

Read when discovering and reading infrastructure in Stage 1. The goal is complete source coverage within a stated boundary and a resolved effective environment, not a guess at live deployment from filenames.

If the target root contains `.codegraph/`, use CodeGraph before ordinary code searches or reads. Its excerpts cover only the ranges returned. Without an index use normal tools; do not create one.

## Discover scope

Record the source root, HEAD and dirty state when available, and exclusions. Analyze the working tree as it is; do not substitute `git archive HEAD` for a dirty checkout. Reconcile any index against the filesystem, because indexes can miss untracked or hidden files.

Inventory every first-party deployment root and environment, including hidden directories, beyond names such as `infra/`:

- Terraform/CDK/CloudFormation/Pulumi/Bicep, local modules and templates, policies.
- Containers, Compose, Kubernetes/Helm/Kustomize, serverless, Firebase/Hosting, ingress/CDN/network/storage, autoscaling, CPU/memory/concurrency/timeouts, region and size.
- Build/deploy scripts, CI/CD workflows, environment overlays, variables and defaults, deploy-time arguments.
- Settings embedded in application code, schemas/migrations/indexes/rules, jobs/queues, observability, retention, backups.
- Runtime configuration that sets capacity: `config/puma.rb`, `config/sidekiq.yml`, `config/database.yml`, gunicorn/uwsgi/pm2 configs, `nginx.conf`, systemd `*.service` units, `app.json`, `scalingo.json`, `.env*.sample` (never a real `.env`).

Authorisation classes under `policies/`, ORM migration code, issue templates and other non-workflow `.github` files are not infrastructure; inside `policies/` and `migrations/` only IaC and SQL/schema files are.

Classify alternatives, examples, tests and obsolete deployment intent; never add mutually exclusive environments together. Exclude credentials, secret-bearing state, dependency caches and previous reports. Treat symlinks as boundaries. Large or inconvenient first-party infrastructure is still in scope.

## Read fully and close references

Read every discovered infrastructure file in full, not only matching lines. Follow local modules, templates, imports, env-file references, overlays and deploy arguments to effective values. A variable default does not establish its deployed override. Track remote modules and external templates separately with their pinned version; a module name does not prove what it creates. Inaccessible source, unknown active environment, or missing configuration remains a gap.

## infra-coverage.json

Start from the file `scan_repo.py --bootstrap` writes: every discovered infrastructure file, `unread`, with test-and-lint CI already `ci-non-deploy` and external references already in `unresolved`. Update each entry as you read it. It holds:

- `files[]`: `path` (repo-relative), `read_status` (`complete`, `partial` or `unread`), `classification` (`deployed-intent`, `alternative-environment`, `example/test`, `ci-non-deploy`, `unresolved`), `environment`, resources, resolved values.
- `unresolved`: external modules, unknown overrides, ambiguous environments, each linked to the affected limit, step or price.
- `status`: your declared verdict.

**CI workflows.** A CI file (`.github/workflows/`, `.gitlab-ci.yml`, `.circleci/`) must be read in full only when it builds, deploys or sets runtime resources: an image or artefact build, a deploy tool or cloud CLI, a deployment environment, a call to a remote workflow. The checker decides this from the file's content and lists the rest under `ci_non_deploy_files`; those test and lint workflows need not be read or listed, and do not block complete coverage. If you list one, give it `classification` `ci-non-deploy`.

`"<skill>/scripts/check_artifacts.py"` discovers infrastructure files itself and overwrites `status` with the computed value (keeping yours as `declared_status`). It is `complete` only when every discovered file other than a `ci-non-deploy` workflow is listed with `read_status: complete`, no external module or unresolved reference exists, and `unresolved` is empty; `absent` when nothing is found; otherwise `partial`. It lists missing and unread files. `read_status` is self-reported, so set it to `complete` only for files you actually read in full. Complete coverage proves source review, not deployed state.

## deployment.json

```json
{"configured": [{"host": "...", "plan_tier": "...", "region": "...", "evidence": ["path:line"]}],
 "verified": {"status": "unverified", "evidence": []},
 "current_monthly_spend_usd": null, "spend_status": "unknown", "spend_source": ""}
```

- `verified.status` stays `unverified` unless evidence from outside the repository (console, CLI output, billing export, user statement) shows the live deployment.
- Spend defaults to `null` / `unknown`. Never write 0 because a config names a free tier. `user-provided` or `measured` need `spend_source`.
- `plan.json` `baseline_monthly_cost` must equal the recorded spend, or be omitted when spend is unknown.

## Recommend from the actual constraint

Each recommendation cites the current resource and application path, explains the constraint, names the smallest viable change, and costs it. Check interactions: replicas × per-process pools, autoscaling versus quotas, producer versus consumer rates, batch duration versus schedule, retention and egress growth. Prefer configuration, query/index, batching, pagination, caching or retention fixes; propose a new service only for a demonstrated requirement that cheaper options fail. A 100x scenario alone does not justify another cloud, microservices or Kubernetes.
