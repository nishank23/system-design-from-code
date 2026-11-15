#!/usr/bin/env python3
"""Download a provider's official bulk price feed and keep only the records that were asked for.

Usage:
  fetch_prices.py --provider aws --service AmazonEC2 --region us-east-1 \\
      --filter instanceType=t3.medium --filter operatingSystem=Linux --filter tenancy=Shared \\
      --filter preInstalledSw=NA --filter capacitystatus=Used --out OUTPUT_DIR

Every --filter is name=value and all must match (case is ignored). On AWS a name is a product
attribute, or sku or productFamily. The matching records are saved as one small JSON file under
OUTPUT_DIR/pages/ with the feed's URL, the fetch time and the SHA-256 of the whole download, and
{"entries": [...]} is printed, ready for prices.json: one entry per on-demand rate, with "tiers"
when the rate changes with volume. Run check_prices.py on the result as usual.

Nothing is estimated. A download that fails, a feed that does not parse, filters that match no
record or more than --max-records, and a provider with no feed here each print the blocker and
exit non-zero with nothing written. Exit 0 written, 1 blocked, 2 bad arguments.
A regional feed can be hundreds of MB (AmazonEC2); it is held in memory while it is filtered.
Standard library only.
"""
import argparse
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
TIMEOUT_SECONDS = 120


class Blocked(Exception):
    """The price could not be fetched or found; the message says why."""


def download(url):
    """The bytes at url. Raises Blocked on any network or HTTP failure."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "price-feed-fetcher"})
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Blocked(f"could not download {url}: {exc}") from exc


# --- AWS: the Price List bulk feed, one offer file per service and region ---------------------------------

def aws_url(service, region):
    return f"https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{service}/current/{region}/index.json"


def aws_fields(product):
    """The names a filter can use for one product, lower-cased, with their values."""
    fields = {str(k).lower(): str(v) for k, v in (product.get("attributes") or {}).items()}
    fields.update(sku=str(product.get("sku", "")), productfamily=str(product.get("productFamily", "")))
    return fields


def aws_records(feed, filters):
    """(matching records, values seen for each filter name). A record is one product with its on-demand terms."""
    products = feed.get("products") if isinstance(feed, dict) else None
    if not isinstance(products, dict):
        raise Blocked("the feed has no products object; it is not an AWS offer file")
    on_demand = (feed.get("terms") or {}).get("OnDemand") or {}
    records, seen = [], {name: set() for name in filters}
    for sku, product in products.items():
        fields = aws_fields(product)
        for name in filters:
            if fields.get(name):
                seen[name].add(fields[name])
        if all(fields.get(name, "").lower() == value.lower() for name, value in filters.items()):
            records.append({"sku": sku, "product": product, "terms": {"OnDemand": on_demand.get(sku) or {}}})
    return records, seen


def aws_rates(record):
    """One rate per on-demand offer term: {"sku", "rate", "unit", "currency", "description", "steps"}, where
    steps are (first unit, last unit or None, price as the feed writes it), in order. A term with more than
    one step is a tiered rate."""
    rates = []
    for code, term in sorted(record["terms"]["OnDemand"].items()):
        steps, units, currencies, text = [], set(), set(), []
        for dimension in (term.get("priceDimensions") or {}).values():
            price = dimension.get("pricePerUnit") or {}
            if len(price) != 1:
                raise Blocked(f"sku {record['sku']} term {code} does not quote exactly one currency")
            (currency, amount), = price.items()
            try:
                begin = float(dimension.get("beginRange", 0))
                end = dimension.get("endRange", "Inf")
                end = None if str(end).lower() == "inf" else float(end)
                float(amount)
            except (TypeError, ValueError) as exc:
                raise Blocked(f"sku {record['sku']} term {code} has a price or range that is not a number") from exc
            steps.append((begin, end, amount))
            units.add(str(dimension.get("unit", "")))
            currencies.add(currency)
            text.append(str(dimension.get("description", "")))
        if not steps:
            continue
        if len(units) != 1 or len(currencies) != 1:
            raise Blocked(f"sku {record['sku']} term {code} mixes units or currencies")
        steps.sort(key=lambda step: step[0])
        rates.append({"sku": record["sku"], "rate": code, "unit": units.pop(), "currency": currencies.pop(),
                      "description": "; ".join(t for t in text if t), "steps": steps})
    return rates


# To add a provider: a function for the feed URL, one that returns (records, values seen per filter name) from
# the parsed feed, and one that turns a record into rates shaped as aws_rates returns them. A rate's price
# must appear in the saved extract as "<CURRENCY>": "<amount>", which is how check_prices.py confirms it.
PROVIDERS = {"aws": {"url": aws_url, "records": aws_records, "rates": aws_rates}}


def price_entries(rates, base):
    """prices.json entries for the rates of the saved records. `base` holds the fields every entry shares."""
    entries = []
    for rate in rates:
        quotes = [f'"{rate["currency"]}": "{amount}"' for _, _, amount in rate["steps"]]
        entry = {"id": f"{base['id_prefix']}-{rate['sku']}-{rate['rate'].split('.')[-1]}".lower(),
                 "source_url": base["source_url"], "fetched_at": base["fetched_at"], "region": base["region"],
                 "sku": rate["sku"], "unit": rate["unit"], "currency": rate["currency"],
                 "description": rate["description"], "page_path": base["page_path"],
                 "page_sha256": base["page_sha256"], "price_excerpt": quotes[0], "status": "unverified",
                 "note": base["note"]}
        if len(rate["steps"]) == 1:
            entry["unit_price"] = float(rate["steps"][0][2])
        else:  # a rate that changes with volume: up_to is the last unit each step covers
            entry["tiers"] = [{"up_to": end, "unit_price": float(amount), "price_excerpt": quote}
                              for (_, end, amount), quote in zip(rate["steps"], quotes)]
        entries.append(entry)
    return entries


def fetch(provider, service, region, filters, out, max_records=20, download=download, now=None):
    """Download, filter, save the extract under out/pages/ and return {"entries": [...]}. Raises Blocked."""
    if provider not in PROVIDERS:
        raise Blocked(f"provider '{provider}' has no bulk feed here (supported: {', '.join(sorted(PROVIDERS))}); "
                      "fetch its official price page yourself")
    api = PROVIDERS[provider]
    url = api["url"](service, region)
    data = download(url)
    try:
        feed = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise Blocked(f"the feed at {url} is not JSON: {exc}") from exc
    records, seen = api["records"](feed, filters)
    if not records:
        hints = "; ".join(f"{name}: " + (", ".join(sorted(values)[:15]) or "no such field")
                          for name, values in seen.items())
        raise Blocked(f"no record at {url} matches {filters}. Values in the feed: {hints or 'no filters given'}")
    if len(records) > max_records:
        raise Blocked(f"{len(records)} records match; narrow the filters to at most {max_records}")
    rates = [rate for record in records for rate in api["rates"](record)]
    if not rates:
        raise Blocked("the matching records have no on-demand price")
    fetched_at = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    feed_sha256 = hashlib.sha256(data).hexdigest()
    extract = {"source_url": url, "fetched_at": fetched_at, "feed_sha256": feed_sha256, "provider": provider,
               "service": service, "region": region, "filters": filters,
               "publication_date": feed.get("publicationDate"), "feed_version": feed.get("version"),
               "records": records}
    text = json.dumps(extract, indent=1, sort_keys=True) + "\n"
    digest = hashlib.sha256(text.encode()).hexdigest()
    name = f"{provider}-{service}-{region}-{digest[:8]}.json".lower()
    pages = Path(out) / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    (pages / name).write_text(text)
    base = {"id_prefix": f"{provider}-{service}-{region}", "source_url": url, "fetched_at": fetched_at,
            "region": region, "page_path": name, "page_sha256": digest,
            "note": f"{name} is an extract: the {len(records)} matching record(s) of {url}, "
                    f"whose full download had SHA-256 {feed_sha256}"}
    return {"entries": price_entries(rates, base)}


def main(argv=None, download=download):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provider", required=True)
    ap.add_argument("--service", required=True, help="the provider's service code, for example AmazonEC2")
    ap.add_argument("--region", required=True)
    ap.add_argument("--filter", action="append", default=[], metavar="NAME=VALUE",
                    help="a field every saved record must have; repeat for several")
    ap.add_argument("--out", required=True, help="run directory; the extract is saved under its pages/ folder")
    ap.add_argument("--max-records", type=int, default=20)
    args = ap.parse_args(argv)
    filters = {}
    for item in args.filter:
        name, sep, value = item.partition("=")
        if not sep or not name.strip() or not value.strip():
            print(f"error: --filter {item!r} is not NAME=VALUE", file=sys.stderr)
            return 2
        filters[name.strip().lower()] = value.strip()
    for label, value in (("--provider", args.provider), ("--service", args.service), ("--region", args.region)):
        if not SAFE.fullmatch(value):
            print(f"error: {label} {value!r} may hold only letters, digits, '.', '_' and '-'", file=sys.stderr)
            return 2
    try:
        result = fetch(args.provider.lower(), args.service, args.region, filters, args.out, args.max_records,
                       download)
    except Blocked as blocker:
        print(f"blocked: {blocker}. No price was written.", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
