# Pricing and cost arithmetic

Read when costing the current architecture and plan steps in Stage 4. This file holds a procedure, not rates. A remembered or cached rate is not current.

## Fetch

1. List the services the effective architecture and plan steps use: provider, region, tier/SKU, currency, unit, billing period, purchase model, quantity.
2. Use an official pricing API or the provider's official pricing page (for example [AWS Price List](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html), [Azure Retail Prices](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices), [Google Cloud Billing catalog](https://cloud.google.com/billing/docs/how-to/get-pricing-information-api)). Check a tool's freshness; it may bundle stale data.
3. Save only the page or response that holds the quoted price, under `<out>/pages/`, and record its SHA-256. Do not save index pages, search results or responses you did not quote. Fetch each page once and reuse it.
4. A saved page is at most 2 MB. From a larger feed, save only the matching record (the JSON object that holds the price) as its own `.json` file, hash that file, and say so in the entry: a `note` that the file is an extract and which request returned it.
5. For AWS, `python3 scripts/fetch_prices.py --provider aws --service <service code> --region <region> --filter <name>=<value> ... --out <out>` does steps 2 to 4: it downloads the Price List bulk feed, saves only the matching records under `<out>/pages/` with the URL, fetch time and SHA-256, and prints the `prices.json` entries (with `tiers` for a rate that changes with volume). A filter name is a product attribute (`instanceType`, `operatingSystem`, `group`, ...), `sku` or `productFamily`; when nothing matches it lists the values the feed has. It prints the blocker and exits non-zero when the download fails or the filters match nothing or too much; record that blocker and leave the price `null`. Other providers: fetch the official page yourself.
6. If access fails, record the blocker. Do not buy access or change credentials to finish a quote. Keep keys and account IDs out of reports.

Public list prices do not establish negotiated charges or free-tier eligibility.

## prices.json

`{"entries": [...]}`, one entry per rate:

| Field | Meaning |
|---|---|
| `id` | Stable ID cited by plan steps in `price_refs` |
| `source_url` | Official page or API URL |
| `fetched_at` | UTC ISO time of the fetch |
| `region`, `sku`, `unit`, `currency` | Provider-native identity and billing unit. `currency` is the ISO code the page quotes; the excerpt must show `unit_price` in it (symbol or code). Never convert; one plan cites one currency |
| `unit_price` | Number, or `null` when unknown (never 0) |
| `price_excerpt` | Verbatim text from the saved page containing the price |
| `tiers` | Optional, for a rate that changes with volume: `[{"up_to": 1000000, "unit_price": 0.4}, {"up_to": null, "unit_price": 0.2}]`. `up_to` is the last billable unit per month the tier covers, rising; only the last may be `null` (no upper bound). Replaces `unit_price`. Each tier's price must appear in the entry's `price_excerpt`, or in a `price_excerpt` of its own on the tier |
| `page_path`, `page_sha256` | Saved page, relative to the pages directory, and its hash |
| `status` | `verified_live`, `unverified`, `synthetic` or `unknown` |

Add free-tier scope, minimums and the quantity formula when relevant. Record volume tiers in `tiers`, as the page states them; do not average them into one rate. A user-provided estimate is `unverified`. Synthetic prices test arithmetic only.

Verify with:

```
python3 scripts/check_prices.py <out>/prices.json --since <analysis start ISO time> [--pages DIR]
```

It prints one line per entry and `overall: complete|partial`; exit 0 complete, 1 partial, 2 bad input. An entry verifies only if the saved page is inside the pages directory, its hash matches, the excerpt appears in it, and it was fetched after `--since`. With `tiers`, every tier is checked like a single price and one unverified tier fails the entry. Downgrade every entry it does not verify; never call one live. A plan step with a non-zero cost must cite a verified price or set `cost_status` to `unverified` or `unknown`.

**JSON feeds.** For a saved feed (`page_path` ending `.json`) the excerpt may show `unit_price` as a JSON number or numeric string (`"unitPrice": 0.0116`, `"USD": "0.0116000000"`) with no currency symbol, when the same file states the currency: every currency key in it (`currency`, `currencyCode`) names the entry's `currency`, or the price sits under such a key or under the ISO code used as a key. A price split into parts (`units` plus `nanos`) or given in minor units does not verify this way; mark it `unverified`. HTML pages keep the symbol-or-code rule.

## Arithmetic

Normalize quantities to billing units first. Hourly: `rate × billed hours × quantity`; 730 hours is a convention, so state the hours used. Use the provider's GB/GiB basis, billing increments, minimums and tier order. For request/token/data services state the operation mix, allowances and per-million conversion.

Record separately: current monthly cost (from `deployment.json`; unknown stays unknown), each step's monthly delta, cumulative delta and resulting total, one-time migration effort. Replacements remove charges; show both sides. Include egress, cross-zone traffic, NAT/load balancer, storage/IOPS, backups, log retention, minimum instances and third-party fees only where the architecture uses them. If a material rate or quantity is missing, show a known subtotal and partial coverage, never an exact verified total. Unknown baseline spend makes total-budget compliance unknown; an incremental budget can still constrain deltas.
