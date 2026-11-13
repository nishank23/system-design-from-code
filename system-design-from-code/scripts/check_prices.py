#!/usr/bin/env python3
"""Verify prices.json entries against saved copies of official pricing pages.

Usage:
  check_prices.py prices.json --since 2026-01-01T00:00:00Z [--pages DIR]

Each entry names the page it came from (``source_url``), when it was fetched
(``fetched_at``), the saved page (``page_path``, relative to the pages
directory) and that file's ``page_sha256``, plus a verbatim ``price_excerpt``.
An entry is verified only when the saved page exists inside the pages
directory, its hash matches, the excerpt appears in it, and it was fetched
between ``--since`` and now. Prints one line per entry and ``overall: <status>``.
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


def _amounts(text):
    return {float(m.replace(",", "")) for m in re.findall(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)", text or "")}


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
    page = price.get("page_path")
    try:
        if not isinstance(page, str) or not page:
            raise ValueError("no page_path")
        path = (pages_root / page).resolve()
        if not path.is_relative_to(pages_root):
            raise ValueError("page outside pages directory")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != price.get("page_sha256"):
            errors.append("page hash mismatch")
        quote = price.get("price_excerpt", "")
        if not isinstance(quote, str) or not quote or (quote.encode() not in data and quote not in page_text(data)):
            errors.append("price excerpt absent from saved page")
    except (OSError, TypeError, ValueError):
        errors.append("missing saved pricing page")
    if not re.match(r"https?://[^\s/]+\.[^\s]+$", str(price.get("source_url") or "")):
        errors.append("source_url is not an http(s) URL")
    unit_price = price.get("unit_price")
    if isinstance(unit_price, bool) or not isinstance(unit_price, (int, float)) \
            or not math.isfinite(unit_price) or unit_price < 0:
        errors.append("unit_price must be a finite nonnegative number")
    elif not any(abs(unit_price - a) <= 1e-12 + abs(a) * 1e-9 for a in _amounts(price.get("price_excerpt", ""))):
        errors.append("unit_price does not appear in the quoted excerpt")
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
