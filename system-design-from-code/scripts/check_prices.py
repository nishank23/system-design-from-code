#!/usr/bin/env python3
"""Verify prices.json entries against saved copies of official pricing pages.

Usage:
  check_prices.py prices.json --since 2026-01-01T00:00:00Z [--pages DIR]

Each entry names the page it came from (``source_url``), when it was fetched
(``fetched_at``), the saved page (``page_path``, relative to the pages
directory) and that file's ``page_sha256``, plus a verbatim ``price_excerpt``.
An entry is verified only when the saved page exists inside the pages
directory, its hash matches, the excerpt appears in it, the excerpt shows
``unit_price`` as an amount in the entry's ``currency`` (symbol or ISO code;
amounts are never converted), and it was fetched between ``--since`` and
now. A saved JSON feed (``page_path`` ending ``.json``) has no currency
symbols, so its excerpt may instead show ``unit_price`` as a JSON number or
numeric string (``"unitPrice": 0.0116`` or ``"USD": "0.0116000000"``), when
the same file states the currency: every currency key in it names the entry's
``currency``, or the price sits under such a key or under the ISO code used
as a key. An entry with ``tiers`` (``[{"up_to": units or null, "unit_price"}]``)
has every tier's price checked the same way, against the tier's own
``price_excerpt`` or else the entry's. Prints one line per entry and
``overall: <status>``.
Exit 0 when every entry verifies, 1 when any does not, 2 on unreadable input.
Standard library only.
"""
import argparse
import hashlib
import html
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

REQUIRED = ("source_url", "fetched_at", "region", "sku", "unit", "currency")


def page_text(data):
    """Visible text of a saved page: tags removed, entities decoded, spaces collapsed."""
    text = data.decode("utf-8", errors="replace")
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


# Symbols accepted next to the ISO code. Any other currency is matched by its ISO code only.
# A bare "$" is USD only: the other dollars need their prefix.
SYMBOLS = {"USD": ("US$", "$"), "EUR": ("\u20ac",), "GBP": ("\u00a3",), "ZAR": ("R",), "INR": ("\u20b9", "Rs.", "Rs"),
           "AUD": ("A$",), "CAD": ("C$",), "SGD": ("S$",), "NZD": ("NZ$",), "HKD": ("HK$",), "JPY": ("\u00a5",)}
# Currencies whose prices use "," only to group digits and "." as the decimal mark.
COMMA_GROUPS = frozenset({"USD", "GBP", "INR", "AUD", "CAD", "SGD", "NZD", "HKD", "JPY", "ZAR"})
NUMBER = r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|\d[\d.,]*\d|\d"


def _values(number, currency=None):
    """Values a printed number can mean: '1,234.56' and '1.234,56' are 1234.56; '1,234' is 1234 or 1.234.
    In a COMMA_GROUPS currency a comma only groups digits, so '1,234' is 1234 alone."""
    digits = re.sub(r"[^\d.,]", "", number)
    if currency in COMMA_GROUPS:
        # A leading-zero number is never grouped, and a comma here is never a decimal mark: no reading.
        if digits.count(".") > 1 or ("," in digits and digits.startswith("0")):
            return set()
        return {float(digits.replace(",", ""))}
    seps = re.findall(r"[.,]", digits)
    if not seps:
        return {float(digits)}
    head, _, tail = digits.rpartition(seps[-1])
    whole, values = re.sub(r"[.,]", "", head), set()
    if seps.count(seps[-1]) == 1:  # the last separator is the decimal mark
        values.add(float(f"{whole}.{tail}"))
    if not digits.startswith("0") and len(set(seps)) == 1 and len(tail) == 3 and all(len(g) in (2, 3) for g in re.split(r"[.,]", head)[1:]):
        values.add(float(whole + tail))  # every separator groups digits (thousands, or lakh as in 2,49,000)
    return values


def _amounts(text, currency="USD"):
    """Amounts in text written in the given currency (symbol or ISO code, before or after the number)."""
    code = str(currency or "").upper()
    marks = "|".join(re.escape(m) for m in (*SYMBOLS.get(code, ()), code) if m)
    if not marks:
        return set()
    # A letter before a mark means another currency (CA$, EUR ending in R); a mark followed by a
    # number belongs to that number, not to the one before it.
    # Scientific notation (1.2e-5) is rejected whole: neither its mantissa nor its exponent is an amount.
    mantissa, exponent = r"(?![\d.,]*[eE][+-]?\d)", r"(?<![\d.,][eE])(?<![\d.,][eE][+-])"
    pattern = (rf"(?<![A-Za-z])(?:{marks})\s*({NUMBER}){mantissa}"
               rf"|{exponent}({NUMBER}){mantissa}\s*(?:{marks})(?![A-Za-z]|\s*\d)")
    return {v for m in re.finditer(pattern, text or "") for v in _values(m.group(1) or m.group(2), code)}


JSON_NUMBER = r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
# A whole string, or a bare number that is not part of a word, a date or a longer number.
JSON_TOKEN = re.compile(rf'"((?:[^"\\]|\\.)*)"|(?<![\w.+-])({JSON_NUMBER})(?![\w.])')


def _json_number(value):
    """The number a JSON value states: a number, or a string holding nothing but one; otherwise None."""
    if isinstance(value, str):
        value = float(value) if re.fullmatch(JSON_NUMBER, value.strip()) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _json_values(excerpt):
    """Numbers an excerpt of JSON text states as values: bare numbers and numeric strings.
    A number inside a longer string ("t3.medium", "2026-11-01") is not a value."""
    found = (_json_number(m.group(1) if m.group(1) is not None else float(m.group(2)))
             for m in JSON_TOKEN.finditer(excerpt))
    return {value for value in found if value is not None}


def _json_currencies(node):
    """Every currency a parsed feed names in a currency key ("currency", "currencyCode", ...)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if "currency" in key.lower() and isinstance(value, str):
                yield value.strip().upper()
            yield from _json_currencies(value)
    elif isinstance(node, list):
        for item in node:
            yield from _json_currencies(item)


def _json_prices(node, code, currency=None):
    """(number, currency) for each number or numeric string in a parsed feed. The currency is the nearest one
    stated above the value: a currency key on the same or an enclosing object, or `code` used as a key."""
    if isinstance(node, dict):
        for key, value in node.items():
            if "currency" in key.lower() and isinstance(value, str):
                currency = value.strip().upper()
        for key, value in node.items():
            yield from _json_prices(value, code, code if key.upper() == code else currency)
    elif isinstance(node, list):
        for item in node:
            yield from _json_prices(item, code, currency)
    elif _json_number(node) is not None:
        yield _json_number(node), currency


def _matches(value, amounts):
    return any(abs(value - a) <= 1e-12 + abs(a) * 1e-9 for a in amounts)


def _json_feed_error(data, excerpt, unit_price, currency):
    """Problem with a price quoted from a saved JSON feed, or None. The excerpt must show unit_price as a JSON
    number or numeric string, and the file must state the entry's currency: every currency key in it names
    that currency, or the price sits under such a key or under the ISO code used as a key."""
    if not isinstance(excerpt, str) or not _matches(unit_price, _json_values(excerpt)):
        return "unit_price does not appear in the quoted excerpt"
    try:
        feed = json.loads(data)
    except (ValueError, RecursionError):
        return "saved JSON feed does not parse"
    code = str(currency or "").upper()
    if code and (set(_json_currencies(feed)) == {code}
                 or _matches(unit_price, [number for number, stated in _json_prices(feed, code) if stated == code])):
        return None
    return f"currency {code or '?'} is not confirmed by a currency key or code in the saved JSON feed"


def _quoted(quote, data):
    return isinstance(quote, str) and bool(quote) and (quote.encode() in data or quote in page_text(data))


def _price_errors(unit_price, quote, currency, page, data, label="unit_price"):
    """Problems with one quoted price: it must be a number that the excerpt shows in the entry's currency."""
    if isinstance(unit_price, bool) or not isinstance(unit_price, (int, float)) \
            or not math.isfinite(unit_price) or unit_price < 0:
        return [f"{label} must be a finite nonnegative number"]
    if _matches(unit_price, _amounts(quote if isinstance(quote, str) else "", currency)):
        return []
    # No amount with a currency mark, as on an HTML page. A saved JSON feed gets its own rule.
    feed = data is not None and page.lower().endswith(".json")
    error = (_json_feed_error(data, quote, unit_price, currency) if feed
             else "unit_price does not appear in the quoted excerpt")
    return [error.replace("unit_price", label)] if error else []


def _tier_errors(price, page, data):
    """Problems with an entry's tiers: rising up_to (billable units), only the last open-ended (null), and
    each tier's price quoted like a single price, in the tier's own price_excerpt or else the entry's."""
    tiers = price["tiers"]
    if not isinstance(tiers, list) or not tiers or not all(isinstance(t, dict) for t in tiers):
        return ["tiers must be a non-empty list of objects"]
    errors, last = [], 0
    for i, tier in enumerate(tiers):
        cap = tier.get("up_to")
        if cap is None and i == len(tiers) - 1:
            pass
        elif isinstance(cap, bool) or not isinstance(cap, (int, float)) or not math.isfinite(cap) or cap <= last:
            errors.append(f"tiers[{i}].up_to must be a number above the tier before it"
                          + ("" if i == len(tiers) - 1 else " (only the last tier may be null)"))
        else:
            last = cap
        quote = tier.get("price_excerpt", price.get("price_excerpt"))
        if "price_excerpt" in tier and data is not None and not _quoted(quote, data):
            errors.append(f"tiers[{i}] price excerpt absent from saved page")
        errors += _price_errors(tier.get("unit_price"), quote, price.get("currency"), page, data,
                                f"tiers[{i}].unit_price")
    return errors


def _time(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _check_entry(price, since, pages_root, records):
    errors = [f"missing {key}" for key in REQUIRED if not price.get(key)]
    if since is not None:
        try:
            fetched = _time(price.get("fetched_at", ""))
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=timezone.utc)
            if fetched < since or fetched > datetime.now(timezone.utc):
                errors.append("price not fetched during this analysis")
        except (ValueError, TypeError):
            errors.append("invalid fetch time")
    page, data = price.get("page_path"), None
    try:
        if not isinstance(page, str) or not page:
            raise ValueError("no page_path")
        path = (pages_root / page).resolve()
        if not path.is_relative_to(pages_root):
            raise ValueError("page outside pages directory")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != price.get("page_sha256"):
            errors.append("page hash mismatch")
        if not _quoted(price.get("price_excerpt", ""), data):
            errors.append("price excerpt absent from saved page")
    except (OSError, TypeError, ValueError):
        errors.append("missing saved pricing page")
    if not re.match(r"https?://[^\s/]+\.[^\s]+$", str(price.get("source_url") or "")):
        errors.append("source_url is not an http(s) URL")
    if "tiers" in price:  # the tiers are the price; unit_price is not used
        errors += _tier_errors(price, page, data)
    else:
        errors += _price_errors(price.get("unit_price"), price.get("price_excerpt"), price.get("currency"), page, data)
    if records is not None:
        record = records.get(page)
        if record is None:
            errors.append("page is not in the page index")
        elif record.get("source_url") != price.get("source_url"):
            errors.append("source_url differs from the saved page")
    return errors


def verify_prices(prices, since, pages_dir, page_index=None):
    """Return {"entries": [...], "status": "complete"|"partial"}.

    ``since`` is an ISO time; ``None`` skips the freshness check (callers must
    say so). ``page_index`` is an optional list of {"page_path", "source_url"}
    records for pages fetched by a trusted fetcher; with it each entry must
    name an indexed page's URL and quote its ``unit_price`` in the excerpt.
    """
    entries = prices.get("entries", []) if isinstance(prices, dict) else []
    records = None
    if page_index is not None:
        records = {r.get("page_path"): r for r in page_index if isinstance(r, dict)}
    cutoff = None
    if since is not None:
        cutoff = _time(since)
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=timezone.utc)
    pages_root = Path(pages_dir).resolve()
    checked = []
    for price in entries:
        if not isinstance(price, dict):
            continue
        synthetic = price.get("status") == "synthetic"
        errors = _check_entry(price, cutoff, pages_root, records)
        ok = not errors and not synthetic
        checked.append({**price, "verified_live": ok, "evidence_errors": errors,
                        "status": "synthetic" if synthetic else ("verified_live" if ok else "unverified")})
    status = "complete" if checked and all(p["verified_live"] for p in checked) else "partial"
    return {"entries": checked, "status": status}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("prices")
    ap.add_argument("--pages", help="directory of saved pages (default: <dir of prices.json>/pages)")
    ap.add_argument("--since", required=True, help="ISO time the analysis started")
    args = ap.parse_args(argv)
    try:
        prices = json.loads(Path(args.prices).read_text())
        _time(args.since)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    pages = args.pages or str(Path(args.prices).resolve().parent / "pages")
    result = verify_prices(prices, args.since, pages)
    for e in result["entries"]:
        detail = "; ".join(e["evidence_errors"]) or "ok"
        print(f"{e.get('id', '?')}: {e['status']} ({detail})")
    print(f"overall: {result['status']}")
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
