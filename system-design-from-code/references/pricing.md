# Live pricing and cost arithmetic

Read during Stage 4. This file contains a collection procedure, not current rates. Fetch prices during the analysis run, or capture them once during the current campaign for both matched arms. Record the campaign price-snapshot identity. A cached historical rate does not become live because its file was read today.

## Select and fetch evidence

1. From the effective architecture and proposed steps, enumerate the current services and incremental services relevant to the scenario. Determine provider, region, tier/SKU, billing currency, units, billing period, purchase model, and required quantities. Resolve unknown deployment inputs before claiming an exact cost.
2. Use an available official pricing connector/API, or the provider's official pricing page. Check the tool's origin and freshness; an MCP result may contain bundled/stale data. Tool availability alone does not establish current pricing.
3. Consult current official API documentation for filters, pagination, authentication, and units. Common starting points include [AWS Price List](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html), [Azure Retail Prices](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices), and [Google Cloud Billing catalog](https://cloud.google.com/billing/docs/how-to/get-pricing-information-api). Use the service's pricing page when an API cannot supply the needed rate.
4. Retain the relevant response/page excerpt and its fetch timestamp, source URL, effective date if supplied, and query/SKU identity. Follow response pagination where needed; a partial response cannot prove a price is absent.
5. Reuse each response for the relevant SKUs; avoid repeatedly fetching the same page. If access fails, try another authoritative route when useful, then record the blocker. Do not buy access or change credentials/configuration merely to finish a quote.

Keep API keys and account identifiers out of reports. Public list prices do not establish negotiated account charges or free-tier eligibility. Record account-specific evidence only when available within scope.

## prices.json record

Give every rate a stable ID. Preserve provider-native units and raw evidence, and record:

- Service, SKU/tier, provider, region/location, purchase model, currency, amount, billing unit, tiers/minimums, and tax/discount treatment where supplied.
- Fetch time in UTC, source URL, effective date when supplied, evidence reference, and status: `live_verified`, `historical`, `synthetic`, `unverified`, or `unknown`.
- Quantity assumptions and their source, conversion formula, monthly-period assumption, and which model/plan steps use the rate.
- Free-tier scope/eligibility, included allowances, credits, and documented conditions relevant to the estimate.

Unknown amount is JSON `null`, not zero. A user-provided estimate may be useful as explicitly unverified pricing; it must not pass the live-pricing check. Do not fill missing prices from model memory. Synthetic fixture prices test arithmetic only. If any material rate or quantity is missing, show known subtotals and partial coverage; do not print an exact verified total.

## Calculate costs without hiding assumptions

Normalize quantities to billing units before multiplying. For an hourly service, `monthly cost = hourly rate × billed hours × quantity`; 730 hours is an estimate convention, not a universal billing-month length. Prefer the requested month or state the hours used. Convert bytes using the provider's documented GB/GiB basis, round using its billing increments, and apply minimums/tiered pricing in the correct order.

For request/token/data services, state the billable operation mix, volumes, included allowances, per-million/per-thousand conversion, tiers, cache categories, and any minimum subscription. Do not assume a free tier applies to every environment or discount all usage with a commitment that covers only part of the bill.

Record separately:

- Current monthly operating cost under the scenario.
- Each step's monthly delta, cumulative delta, and resulting monthly total. A replacement may remove existing charges; show both additions and removals.
- One-time migration/implementation charges or effort estimates, with their basis.
- Agent execution charges or estimates in the usage report, never inside application infrastructure spend.

Check data egress, cross-zone/region traffic, NAT/load balancer processing, storage/IOPS, backups, observability retention, replicas/minimum instances, managed proxies, third-party API fees, and licenses when the actual architecture uses them. Show on-demand and discounted estimates separately when useful; identify which totals use. Do not add unrelated services to make a report appear comprehensive.

A total monthly budget comparison requires verified or clearly assumed current spend plus cumulative changes. Missing baseline spend makes total-budget compliance unknown. A known incremental budget can still constrain deltas if explicitly identified as such.
