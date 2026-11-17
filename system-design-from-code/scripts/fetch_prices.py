#!/usr/bin/env python3
"""Fetch official prices and save exactly what was quoted, ready for prices.json and check_prices.py.

Usage:
  fetch_prices.py --provider aws --service AmazonEC2 --region us-east-1 \\
      --filter instanceType=t3.medium --filter operatingSystem=Linux --filter tenancy=Shared \\
      --filter preInstalledSw=NA --filter capacitystatus=Used --out OUTPUT_DIR
  fetch_prices.py --provider azure --service "Virtual Machines" --region westeurope \\
      --filter armSkuName=Standard_D2s_v5 --filter "meterName=D2s v5" --out OUTPUT_DIR
  fetch_prices.py --url OFFICIAL_URL --id ID --region REGION --sku SKU --unit UNIT --currency ISO \\
      --price NUMBER --excerpt "VERBATIM TEXT" --out OUTPUT_DIR

Provider mode. Every --filter is name=value and all must match (case is ignored).
  aws    the Price List bulk feed for one service and region. A name is a product attribute, or sku or
         productFamily. The feed (hundreds of MB for AmazonEC2) is read as a stream, one product or term
         at a time, and hashed as it arrives; only the matching records are kept.
  azure  the Retail Prices API (https://prices.azure.com/api/retail/prices, no sign-in). --service is the
         serviceName and --region the armRegionName; serviceName, armRegionName, armSkuName and meterName
         filters go to the API's $filter, any other name (productName, skuName, type) is matched on the
         returned items. Only "Consumption" (pay-as-you-go) items are kept unless a type filter says otherwise.
The matching records are saved as one small JSON file under OUTPUT_DIR/pages/ with the source URL, the
fetch time and the SHA-256 of what was downloaded, and {"entries": [...]} is printed: one entry per rate,
with "tiers" when the rate changes with volume.

URL mode, for any other official page or API response. It downloads the URL (at most 2 MB), checks that
--excerpt appears in it verbatim and shows --price in --currency as check_prices.py requires, saves the
download unchanged as OUTPUT_DIR/pages/<id>-<hash8>.html (or .json when it parses as JSON) and prints
{"entries": [one entry]} with page_path, page_sha256 and fetched_at filled in.

Nothing is estimated. A download that fails or is too large, a feed that does not parse, filters that
match no record or more than --max-records, an excerpt or price not on the page, and a provider with no
feed here each print the blocker and exit non-zero with nothing written. Exit 0 written, 1 blocked,
2 bad arguments. Standard library only.
"""
import argparse
import codecs
import hashlib
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_prices  # noqa: E402

SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
SERVICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.()&/+-]*")  # Azure service names hold spaces
CURRENCY = re.compile(r"[A-Z]{3}")
TIMEOUT_SECONDS = 120
MAX_PAGE_BYTES = 2_000_000  # a saved page, as pricing.md allows
MAX_RESPONSE_BYTES = 20_000_000  # one Azure API page
MAX_VALUE_CHARS = 64_000_000  # one product or term in a streamed feed; larger means the feed is not what it seems
MAX_SEEN = 200  # distinct values remembered per filter name, for the "no record matches" hint


class Blocked(Exception):
    """The price could not be fetched or found; the message says why."""


def _open(url):
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "price-feed-fetcher"})
        return urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Blocked(f"could not download {url}: {exc}") from exc


def download(url, limit=None):
    """The bytes at url. Raises Blocked on any network or HTTP failure, or when there are more than limit."""
    try:
        with _open(url) as response:
            data = response.read(limit + 1 if limit else -1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Blocked(f"could not download {url}: {exc}") from exc
    if limit and len(data) > limit:
        raise Blocked(f"{url} is larger than {limit:,} bytes; save an extract of the record that holds the price")
    return data


def get(url, fetcher, limit):
    """download(url, limit), or a test's fetcher(url) with the same size limit."""
    if fetcher is None:
        return download(url, limit)
    data = fetcher(url)
    if len(data) > limit:
        raise Blocked(f"{url} is larger than {limit:,} bytes; save an extract of the record that holds the price")
    return data


def slug(text):
    return re.sub(r"[^a-z0-9._-]+", "-", str(text).lower()).strip("-")


class HashingReader:
    """A binary stream that hashes and counts what is read through it."""

    def __init__(self, raw):
        self.raw, self.sha256, self.size = raw, hashlib.sha256(), 0

    def read(self, n=-1):
        data = self.raw.read(n)
        self.sha256.update(data)
        self.size += len(data)
        return data

    def drain(self):
        while self.read(1 << 20):
            pass


class JsonStream:
    """One JSON document read from a binary stream a value at a time: an object's members can be walked
    without decoding the whole object, so a feed of hundreds of MB never sits in memory as one tree.
    Raises ValueError for text that is not JSON."""

    CHUNK = 1 << 20

    def __init__(self, raw, chunk=None):
        self.raw, self.chunk = raw, chunk or self.CHUNK
        self.text = codecs.getincrementaldecoder("utf-8")()
        self.buf, self.pos, self.eof, self.peak = "", 0, False, 0
        self.decoder = json.JSONDecoder()

    def _more(self):
        if self.eof:
            return False
        data = self.raw.read(self.chunk)
        try:
            text = self.text.decode(data, final=not data)
        except UnicodeDecodeError as exc:
            raise ValueError(f"not UTF-8: {exc}") from exc
        self.eof = not data
        if self.pos > self.chunk:  # drop what has been read
            self.buf, self.pos = self.buf[self.pos:], 0
        self.buf += text
        self.peak = max(self.peak, len(self.buf))
        if len(self.buf) - self.pos > MAX_VALUE_CHARS:
            raise ValueError(f"one value is longer than {MAX_VALUE_CHARS:,} characters")
        return bool(text) or not self.eof

    def peek(self):
        """The next character that is not white space, or "" at the end."""
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos] in " \t\r\n":
                self.pos += 1
            if self.pos < len(self.buf):
                return self.buf[self.pos]
            if not self._more():
                return ""

    def take(self, char):
        found = self.peek()
        if found != char:
            raise ValueError(f"{char!r} is missing; found {found[:1]!r}")
        self.pos += 1

    def value(self):
        """The next whole value, decoded. Use only for values known to be small."""
        self.peek()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buf, self.pos)
            except json.JSONDecodeError:
                if not self._more():
                    raise
                continue
            if end == len(self.buf) and self._more():  # a number may go on in the next chunk
                continue
            self.pos = end
            return value

    def members(self):
        """Each key of the object that starts here. Read or skip its value before asking for the next key."""
        self.take("{")
        if self.peek() == "}":
            self.pos += 1
            return
        while True:
            key = self.value()
            if not isinstance(key, str):
                raise ValueError("an object key is not a string")
            self.take(":")
            yield key
            following = self.peek()
            self.pos += 1
            if following == "}":
                return
            if following != ",":
                raise ValueError(f"',' or '}}' is missing; found {following[:1]!r}")

    def items(self):
        """Once per element of the array that starts here; read or skip each element in turn."""
        self.take("[")
        if self.peek() == "]":
            self.pos += 1
            return
        while True:
            yield
            following = self.peek()
            self.pos += 1
            if following == "]":
                return
            if following != ",":
                raise ValueError(f"',' or ']' is missing; found {following[:1]!r}")

    def skip(self):
        """Pass over the next value without holding a large container whole."""
        start = self.peek()
        if start == "{":
            for _ in self.members():
                self.skip()
        elif start == "[":
            for _ in self.items():
                self.skip()
        else:
            self.value()


# --- AWS: the Price List bulk feed, one offer file per service and region ---------------------------------

def aws_url(service, region):
    return f"https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{service}/current/{region}/index.json"


def aws_fields(product):
    """The names a filter can use for one product, lower-cased, with their values."""
    fields = {str(k).lower(): str(v) for k, v in (product.get("attributes") or {}).items()}
    fields.update(sku=str(product.get("sku", "")), productfamily=str(product.get("productFamily", "")))
    return fields


def aws_stream(stream, filters, max_records):
    """(matching records, values seen for each filter name, metadata) from an offer file read as a stream.
    A record is one product with its on-demand terms. At most max_records + 1 records are kept; metadata
    "matched" counts them all. On-demand terms that come before the products are kept until the products
    are read (AWS writes products first)."""
    records, seen, early, matched, meta, has_products = {}, {name: set() for name in filters}, {}, 0, {}, False
    for key in stream.members():
        if key == "products":
            has_products = True
            if stream.peek() != "{":
                raise Blocked("the feed's products is not an object; it is not an AWS offer file")
            for sku in stream.members():
                product = stream.value()
                fields = aws_fields(product if isinstance(product, dict) else {})
                for name in filters:
                    if fields.get(name) and len(seen[name]) < MAX_SEEN:
                        seen[name].add(fields[name])
                if all(fields.get(name, "").lower() == value.lower() for name, value in filters.items()):
                    matched += 1
                    if len(records) <= max_records:
                        records[sku] = {"sku": sku, "product": product, "terms": {"OnDemand": early.get(sku) or {}}}
            early.clear()
        elif key == "terms" and stream.peek() == "{":
            for kind in stream.members():
                if kind != "OnDemand" or stream.peek() != "{":
                    stream.skip()
                    continue
                for sku in stream.members():
                    term = stream.value()
                    if sku in records:
                        records[sku]["terms"]["OnDemand"] = term
                    elif not has_products:
                        early[sku] = term
        elif stream.peek() in "{[":
            stream.skip()
        else:
            meta[key] = stream.value()
    if stream.peek():
        raise ValueError("text after the end of the document")
    if not has_products:
        raise Blocked("the feed has no products object; it is not an AWS offer file")
    meta["matched"] = matched
    return list(records.values()), seen, meta


def aws_records(feed, filters):
    """aws_stream for a feed already parsed: (matching records, values seen for each filter name)."""
    records, seen, _ = aws_stream(JsonStream(io.BytesIO(json.dumps(feed).encode())), filters, 10 ** 9)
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
        currency = currencies.pop()
        rates.append({"sku": record["sku"], "rate": code, "unit": units.pop(), "currency": currency,
                      "description": "; ".join(t for t in text if t), "steps": steps,
                      "quotes": [f'"{currency}": "{amount}"' for _, _, amount in steps]})
    return rates


# --- Azure: the Retail Prices REST API ---------------------------------------------------------------------

AZURE_API = "https://prices.azure.com/api/retail/prices"
AZURE_FILTERS = {"servicename": "serviceName", "armregionname": "armRegionName", "armskuname": "armSkuName",
                 "metername": "meterName"}
AZURE_MAX_PAGES = 20


def azure_url(service, region, filters):
    """The API URL with an OData $filter on serviceName, armRegionName and any armSkuName or meterName filter."""
    terms = {"serviceName": service, "armRegionName": region}
    terms.update({AZURE_FILTERS[name]: value for name, value in filters.items() if name in AZURE_FILTERS})
    expression = " and ".join(f"{field} eq '{value.replace(chr(39), chr(39) * 2)}'" for field, value in terms.items())
    return f"{AZURE_API}?{urllib.parse.urlencode({'$filter': expression}, quote_via=urllib.parse.quote)}"


def azure_query(service, region, filters, fetcher, max_records):
    """(url, matching items, values seen for each client-side filter name, metadata). Follows NextPageLink on
    prices.azure.com only. Items are matched on every filter the API did not apply, and on type Consumption
    unless a type filter is given."""
    url = azure_url(service, region, filters)
    local = {name: value for name, value in filters.items() if name not in AZURE_FILTERS}
    local.setdefault("type", "Consumption")
    items, seen, digests, matched, page, link = [], {name: set() for name in local}, [], 0, 0, url
    while link:
        page += 1
        if page > AZURE_MAX_PAGES:
            raise Blocked(f"more than {AZURE_MAX_PAGES} pages from {url}; narrow the filters")
        if not link.startswith(AZURE_API + "?"):
            raise Blocked(f"the API's next page {link[:120]} is not on {AZURE_API}; not followed")
        data = get(link, fetcher, MAX_RESPONSE_BYTES)
        digests.append(hashlib.sha256(data).hexdigest())
        try:
            body = json.loads(data)
        except (ValueError, RecursionError) as exc:
            raise Blocked(f"the response from {link} is not JSON: {exc}") from exc
        if not isinstance(body, dict) or not isinstance(body.get("Items"), list):
            raise Blocked(f"the response from {link} has no Items list; it is not a Retail Prices response")
        for item in body["Items"]:
            fields = {str(k).lower(): str(v) for k, v in item.items()} if isinstance(item, dict) else {}
            for name in local:
                if fields.get(name) and len(seen[name]) < MAX_SEEN:
                    seen[name].add(fields[name])
            if all(fields.get(name, "").lower() == value.lower() for name, value in local.items()):
                matched += 1
                if len(items) <= max_records:
                    items.append(item)
        link = body.get("NextPageLink")
    return url, items, seen, {"matched": matched, "response_sha256": digests, "pages_read": page}


def azure_rates(items):
    """One rate per meter and SKU: items that share them and differ in tierMinimumUnits are one tiered rate."""
    groups = defaultdict(list)
    for item in items:
        groups[(item.get("skuId"), item.get("meterId"), item.get("type"))].append(item)
    rates = []
    for (sku_id, meter_id, kind), group in sorted(groups.items(), key=lambda g: tuple(str(p) for p in g[0])):
        units = {str(i.get("unitOfMeasure", "")) for i in group}
        currencies = {str(i.get("currencyCode", "")) for i in group}
        if len(units) != 1 or len(currencies) != 1:
            raise Blocked(f"Azure meter {meter_id} mixes units or currencies")
        try:
            group.sort(key=lambda i: float(i.get("tierMinimumUnits") or 0))
            prices = [float(i["retailPrice"]) for i in group]
        except (KeyError, TypeError, ValueError) as exc:
            raise Blocked(f"Azure meter {meter_id} has a price or tier that is not a number") from exc
        begins = [float(i.get("tierMinimumUnits") or 0) for i in group]
        steps = [(begin, begins[n + 1] if n + 1 < len(group) else None, price)
                 for n, (begin, price) in enumerate(zip(begins, prices))]
        first = group[0]
        rates.append({"sku": first.get("armSkuName") or first.get("skuName") or str(sku_id),
                      "rate": f"{sku_id}-{str(meter_id)[:8]}", "unit": units.pop(), "currency": currencies.pop(),
                      "description": f"{first.get('productName', '')}; {first.get('meterName', '')}; {kind}",
                      "steps": steps, "quotes": [f'"retailPrice": {json.dumps(price)}' for price in prices]})
    return rates


# To add a provider: either "url" (service, region) plus "stream" (JsonStream, filters, max_records) for one
# large feed, or "url" plus "records" (parsed feed, filters) for a small one, or "query" (service, region,
# filters, fetcher, max_records) for an API that pages; and "rates" turning records into rates shaped as
# aws_rates returns them ("quotes" optional). A rate's price must appear in the saved extract as quoted, which
# is how check_prices.py confirms it.
PROVIDERS = {"aws": {"url": aws_url, "stream": aws_stream, "rates": aws_rates, "per_record": True},
             "azure": {"query": azure_query, "rates": azure_rates, "per_record": False}}


def price_entries(rates, base):
    """prices.json entries for the rates of the saved records. `base` holds the fields every entry shares."""
    entries = []
    for rate in rates:
        quotes = rate.get("quotes") or [f'"{rate["currency"]}": "{amount}"' for _, _, amount in rate["steps"]]
        entry = {"id": slug(f"{base['id_prefix']}-{rate['sku']}-{rate['rate'].split('.')[-1]}"),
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


def read_feed(url, fetcher, parse):
    """parse(JsonStream) over the download at url, hashed as it streams. Returns (parse result, sha256)."""
    raw = io.BytesIO(fetcher(url)) if fetcher else _open(url)
    try:
        reader = HashingReader(raw)
        try:
            result = parse(JsonStream(reader))
            reader.drain()
        except (ValueError, RecursionError) as exc:
            raise Blocked(f"the feed at {url} is not JSON: {exc}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise Blocked(f"could not download {url}: {exc}") from exc
        return result, reader.sha256.hexdigest()
    finally:
        raw.close()


def fetch(provider, service, region, filters, out, max_records=20, download=None, now=None):
    """Download, filter, save the extract under out/pages/ and return {"entries": [...]}. Raises Blocked.
    `download`, when given, is a function url -> bytes used instead of the network (tests)."""
    if provider not in PROVIDERS:
        raise Blocked(f"provider '{provider}' has no bulk feed here (supported: {', '.join(sorted(PROVIDERS))}); "
                      "use --url with the official page instead")
    api = PROVIDERS[provider]
    if "query" in api:
        url, records, seen, meta = api["query"](service, region, filters, download, max_records)
        downloaded = f"whose {meta['pages_read']} response(s) had SHA-256 {', '.join(meta['response_sha256'])}"
    else:
        url = api["url"](service, region)
        if "stream" in api:
            (records, seen, meta), sha = read_feed(url, download, lambda s: api["stream"](s, filters, max_records))
        else:
            data = get(url, download, 10 ** 12)
            try:
                feed = json.loads(data)
            except (ValueError, RecursionError) as exc:
                raise Blocked(f"the feed at {url} is not JSON: {exc}") from exc
            records, seen = api["records"](feed, filters)
            sha = hashlib.sha256(data).hexdigest()
            meta = {"publicationDate": feed.get("publicationDate"), "version": feed.get("version")} \
                if isinstance(feed, dict) else {}
        meta = {"feed_sha256": sha, "publication_date": meta.get("publicationDate"),
                "feed_version": meta.get("version"), "matched": meta.get("matched", len(records))}
        downloaded = f"whose full download had SHA-256 {sha}"
    matched = meta.pop("matched", len(records))
    if not matched:
        hints = "; ".join(f"{name}: " + (", ".join(sorted(values)[:15]) or "no such field")
                          for name, values in seen.items())
        raise Blocked(f"no record at {url} matches {filters}. Values in the feed: {hints or 'no filters given'}")
    if matched > max_records:
        raise Blocked(f"{matched} records match; narrow the filters to at most {max_records}")
    rates = [rate for record in records for rate in api["rates"](record)] if api.get("per_record", True) \
        else api["rates"](records)
    if not rates:
        raise Blocked("the matching records have no on-demand price")
    fetched_at = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    extract = {"source_url": url, "fetched_at": fetched_at, **meta, "provider": provider, "service": service,
               "region": region, "filters": filters, "records": records}
    text = json.dumps(extract, indent=1, sort_keys=True) + "\n"
    digest = hashlib.sha256(text.encode()).hexdigest()
    name = slug(f"{provider}-{service}-{region}-{digest[:8]}") + ".json"
    pages = Path(out) / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    (pages / name).write_text(text)
    base = {"id_prefix": f"{provider}-{service}-{region}", "source_url": url, "fetched_at": fetched_at,
            "region": region, "page_path": name, "page_sha256": digest,
            "note": f"{name} is an extract: the {len(records)} matching record(s) of {url}, {downloaded}"}
    return {"entries": price_entries(rates, base)}


# --- Any official page: one quoted price -----------------------------------------------------------------

def snapshot(url, entry_id, region, sku, unit, currency, price, excerpt, out, download=None, now=None):
    """Download url (at most 2 MB), confirm the excerpt and the price on it as check_prices.py does, save it
    unchanged under out/pages/ and return {"entries": [entry]}. Raises Blocked."""
    data = get(url, download, MAX_PAGE_BYTES)
    if not check_prices._quoted(excerpt, data):
        raise Blocked(f"the excerpt {excerpt[:80]!r} is not on the page at {url}; copy it verbatim from the page")
    try:
        json.loads(data)
        suffix = ".json"
    except (ValueError, RecursionError):
        suffix = ".html"
    errors = check_prices._price_errors(price, excerpt, currency, f"page{suffix}", data)
    if errors:
        raise Blocked(f"{errors[0]}: the excerpt must show {price:g} in {currency}")
    sha = hashlib.sha256(data).hexdigest()
    name = f"{slug(entry_id)}-{sha[:8]}{suffix}"
    pages = Path(out) / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    (pages / name).write_bytes(data)
    entry = {"id": entry_id, "source_url": url,
             "fetched_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "region": region, "sku": sku, "unit": unit, "currency": currency, "unit_price": price,
             "price_excerpt": excerpt, "page_path": name, "page_sha256": sha, "status": "unverified"}
    return {"entries": [entry]}


def _error(message):
    print(f"error: {message}", file=sys.stderr)
    return 2


def main(argv=None, download=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--provider", help="aws or azure")
    mode.add_argument("--url", help="an official pricing page or API response to snapshot")
    ap.add_argument("--service", help="the provider's service code (AmazonEC2) or name (Virtual Machines)")
    ap.add_argument("--region")
    ap.add_argument("--filter", action="append", default=[], metavar="NAME=VALUE",
                    help="a field every saved record must have; repeat for several")
    ap.add_argument("--out", required=True, help="run directory; pages are saved under its pages/ folder")
    ap.add_argument("--max-records", type=int, default=20)
    for name in ("id", "sku", "unit", "currency", "excerpt"):
        ap.add_argument(f"--{name}", help="URL mode")
    ap.add_argument("--price", type=float, help="URL mode: the unit price the excerpt shows")
    args = ap.parse_args(argv)
    try:
        if args.url:
            missing = [f"--{n}" for n in ("id", "region", "sku", "unit", "currency", "price", "excerpt")
                       if getattr(args, n) in (None, "")]
            if missing:
                return _error(f"--url needs {', '.join(missing)}")
            if not re.match(r"https?://[^\s/]+\.[^\s]+$", args.url):
                return _error(f"--url {args.url!r} is not an http(s) URL")
            if not CURRENCY.fullmatch(args.currency):
                return _error(f"--currency {args.currency!r} is not an ISO code such as USD")
            if not SAFE.fullmatch(args.id):
                return _error(f"--id {args.id!r} may hold only letters, digits, '.', '_' and '-'")
            result = snapshot(args.url, args.id, args.region, args.sku, args.unit, args.currency, args.price,
                              args.excerpt, args.out, download)
        else:
            provider = args.provider.lower()
            filters = {}
            for item in args.filter:
                name, sep, value = item.partition("=")
                if not sep or not name.strip() or not value.strip():
                    return _error(f"--filter {item!r} is not NAME=VALUE")
                filters[name.strip().lower()] = value.strip()
            service_rule = SERVICE_NAME if provider == "azure" else SAFE
            for label, value, rule in (("--provider", args.provider, SAFE), ("--service", args.service, service_rule),
                                       ("--region", args.region, SAFE)):
                if not value or not rule.fullmatch(value):
                    return _error(f"{label} {value!r} is missing or holds characters it may not")
            result = fetch(provider, args.service, args.region, filters, args.out, args.max_records, download)
    except Blocked as blocker:
        print(f"blocked: {blocker}. No price was written.", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
