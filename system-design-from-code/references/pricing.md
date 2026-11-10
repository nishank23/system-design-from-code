# Fetching current prices

Read this during Stage 4. Prices in model memory are out of date by the time anyone reads the plan, so fetch them in this run and record where each came from.

## Order of preference

1. **A pricing MCP server, if one is connected.** Check the available tools first. Known options:
   - `awslabs.aws-pricing-mcp-server` (official AWS, uses the AWS Price List API).
   - `cloudcost-mcp` (AWS, Azure, GCP; no keys needed; GCP may fall back to bundled data, so check its freshness flag).
   - `opencloudcosts` (AWS, Azure, GCP; can include reserved and committed-use rates).
2. **The provider's public pricing API**, called with the shell or a web fetch tool:
   - **Azure**: Retail Prices API, public, no key. Example:
     `https://prices.azure.com/api/retail/prices?$filter=serviceName eq 'Virtual Machines' and armRegionName eq 'centralindia' and skuName eq 'D2s v5'`
   - **AWS**: Price List Query API (`aws pricing get-products --service-code AmazonRDS --filters ...`, needs AWS credentials, endpoint in `us-east-1`), or the public bulk offer files under `https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/`. The bulk files are large; fetch the per-service, per-region file, not the root index of everything.
   - **GCP**: Cloud Billing Catalog API, `https://cloudbilling.googleapis.com/v1/services/<SERVICE_ID>/skus?key=<API_KEY>`. Needs an API key. If the user has none, use the GCP pricing pages and mark the source as a web page.
   - **Other platforms** (Vercel, Render, Fly.io, Supabase, Neon, Railway): fetch their pricing page and record the URL.
3. **The provider's pricing web page**, when no API is reachable.

## Keep it fast

- Decide what to price before fetching anything: only the services the plan adds or grows, and the free-tier limits of services that stay free at the target load.
- One pricing page or API response usually holds every SKU you need for that service. Fetch it once, record all the prices you need from it, and check `prices.json` before any new fetch.
- If a page does not render or an API needs a key you do not have, try one other source, then mark the price `unverified` and move on.

## What to record

Write each price into `.scale-plan/prices.json`:

```json
{
  "rds-db.r6g.large-postgres": {
    "usd_per_hour": 0.0,
    "region": "ap-south-1",
    "sku": "db.r6g.large, Single-AZ, PostgreSQL, On-Demand",
    "source": "awslabs.aws-pricing-mcp-server get_pricing",
    "fetched_at": "2026-11-09T10:00:00Z"
  }
}
```

Convert hourly prices to monthly with 730 hours. Use the user's region, not `us-east-1`, unless they are in it; regional prices differ.

## Costs people forget

- Data transfer out (egress) and cross-AZ traffic.
- NAT gateway hourly charge plus per-GB processing.
- Load balancer hourly charge plus capacity units.
- Managed connection poolers (RDS Proxy is billed per vCPU of the database).
- Storage IOPS and backup storage.
- Third-party API costs that scale with requests (email, SMS, payments, LLM tokens).

If the user has reserved, savings-plan, or committed-use discounts, show on-demand price and the discounted price side by side and say which one the totals use.
