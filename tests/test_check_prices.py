"""check_prices on the fixture prices.json files: pass, partial and bad-input cases."""
import hashlib
import tempfile
import unittest
from pathlib import Path

import support
import check_prices


def verify(name, change=None, since=support.SINCE, page_index=None):
    """Verify one fixture's prices.json, after change(entry) edits its only entry."""
    prices = support.artifact(name, "prices.json")
    if change:
        change(prices["entries"][0])
    return check_prices.verify_prices(prices, since, support.pages(name), page_index)


def fixture_path(name):
    return str(support.FIXTURES / name / "artifacts" / "prices.json")


class PassTests(unittest.TestCase):
    def test_every_fixture_price_verifies(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                result = verify(name)
                self.assertEqual(result["status"], "complete")
                (entry,) = result["entries"]
                self.assertTrue(entry["verified_live"])
                self.assertEqual(entry["status"], "verified_live")
                self.assertEqual(entry["evidence_errors"], [])

    def test_no_since_skips_only_the_freshness_check(self):
        self.assertEqual(verify("docker_postgres", since=None)["status"], "complete")

    def test_excerpt_may_span_markup_in_the_saved_page(self):
        # The firebase page wraps the amount in <b>; the excerpt is matched against visible text.
        self.assertNotIn(b"second: $25.00", (support.pages("firebase_functions") / "sms-pricing.html").read_bytes())
        self.assertEqual(verify("firebase_functions")["status"], "complete")

    def test_matching_page_index(self):
        entry = support.artifact("terraform_lambda", "prices.json")["entries"][0]
        index = [{"page_path": entry["page_path"], "source_url": entry["source_url"]}]
        self.assertEqual(verify("terraform_lambda", page_index=index)["status"], "complete")

    def test_main_exits_zero(self):
        for name in support.NAMES:
            with self.subTest(fixture=name):
                code, out, _ = support.run_main(check_prices.main, [fixture_path(name), "--since", support.SINCE])
                self.assertEqual(code, 0)
                self.assertTrue(out.rstrip().endswith("overall: complete"))


class PartialTests(unittest.TestCase):
    def assert_unverified(self, error, change=None, **kwargs):
        result = verify("terraform_lambda", change, **kwargs)
        self.assertEqual(result["status"], "partial")
        (entry,) = result["entries"]
        self.assertFalse(entry["verified_live"])
        self.assertEqual(entry["status"], "unverified")
        self.assertIn(error, entry["evidence_errors"])

    def test_single_evidence_defects(self):
        cases = (
            ("page hash mismatch", lambda e: e.update(page_sha256="0" * 64)),
            ("price excerpt absent from saved page", lambda e: e.update(price_excerpt="$0.50 per gigabyte")),
            ("unit_price does not appear in the quoted excerpt", lambda e: e.update(unit_price=0.05)),
            ("unit_price must be a finite nonnegative number", lambda e: e.update(unit_price="0.50")),
            ("unit_price must be a finite nonnegative number", lambda e: e.update(unit_price=-0.5)),
            ("missing saved pricing page", lambda e: e.update(page_path="no-such-page.html")),
            ("missing saved pricing page", lambda e: e.update(page_path="../prices.json")),
            ("missing saved pricing page", lambda e: e.pop("page_path")),
            ("missing region", lambda e: e.pop("region")),
            ("missing currency", lambda e: e.update(currency="")),
            ("source_url is not an http(s) URL", lambda e: e.update(source_url="ftp://cloud.example.com/pricing")),
            ("invalid fetch time", lambda e: e.update(fetched_at="last week")),
            ("price not fetched during this analysis", lambda e: e.update(fetched_at="2999-01-01T00:00:00Z")),
        )
        for error, change in cases:
            with self.subTest(error=error):
                self.assert_unverified(error, change)

    def test_price_fetched_before_the_analysis_started(self):
        self.assert_unverified("price not fetched during this analysis", since="2026-11-02T00:00:00Z")

    def test_page_index_must_list_the_page_with_the_same_url(self):
        entry = support.artifact("terraform_lambda", "prices.json")["entries"][0]
        other = [{"page_path": entry["page_path"], "source_url": "https://other.example.com/pricing"}]
        self.assert_unverified("source_url differs from the saved page", page_index=other)
        self.assert_unverified("page is not in the page index", page_index=[])

    def test_synthetic_entry_is_never_verified(self):
        result = verify("terraform_lambda", lambda e: e.update(status="synthetic"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["entries"][0]["status"], "synthetic")
        self.assertFalse(result["entries"][0]["verified_live"])
        self.assertEqual(result["entries"][0]["evidence_errors"], [])

    def test_one_bad_entry_makes_the_file_partial(self):
        prices = support.artifact("docker_postgres", "prices.json")
        prices["entries"].append({**prices["entries"][0], "id": "db-host-huge", "unit_price": 400.0})
        result = check_prices.verify_prices(prices, support.SINCE, support.pages("docker_postgres"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual([e["verified_live"] for e in result["entries"]], [True, False])

    def test_main_exits_one(self):
        code, out, _ = support.run_main(
            check_prices.main, [fixture_path("docker_postgres"), "--since", "2026-11-02T00:00:00Z"])
        self.assertEqual(code, 1)
        self.assertIn("db-host-large: unverified (price not fetched during this analysis)", out)
        self.assertTrue(out.rstrip().endswith("overall: partial"))


class BadInputTests(unittest.TestCase):
    def test_no_usable_entries_is_partial(self):
        for prices in ([], None, "prices", {}, {"entries": []}, {"entries": ["sms-plan-pro", 25]}):
            with self.subTest(prices=prices):
                result = check_prices.verify_prices(prices, support.SINCE, support.pages("firebase_functions"))
                self.assertEqual(result, {"entries": [], "status": "partial"})

    def test_invalid_since_raises(self):
        with self.assertRaises(ValueError):
            verify("firebase_functions", since="not-a-time")

    def test_main_exits_two_on_unreadable_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "prices.json"
            broken.write_text("{not json")
            cases = ([str(Path(tmp) / "missing.json"), "--since", support.SINCE],
                     [str(broken), "--since", support.SINCE],
                     [fixture_path("firebase_functions"), "--since", "not-a-time"])
            for argv in cases:
                with self.subTest(argv=argv[1:]):
                    code, out, err = support.run_main(check_prices.main, argv)
                    self.assertEqual(code, 2)
                    self.assertEqual(out, "")
                    self.assertTrue(err.startswith("error: "))

    def test_main_requires_since(self):
        with self.assertRaises(SystemExit) as raised:
            support.run_main(check_prices.main, [fixture_path("firebase_functions")])
        self.assertEqual(raised.exception.code, 2)


class CurrencyTests(unittest.TestCase):
    def test_amounts_in_the_entry_currency(self):
        cases = (("USD", "Pro plan: $25.00 per month", {25.0}),
                 ("USD", "US$1,234.56 or 99 USD", {1234.56, 99.0}),
                 ("USD", "USD 0.0000166667 per GB-second", {0.0000166667}),
                 ("EUR", "ab \u20ac10,50 pro Monat", {10.5}),
                 ("EUR", "1.234,56 \u20ac", {1234.56}),
                 ("EUR", "EUR 1 234,56", {1234.56}),
                 ("GBP", "\u00a340 per month (GBP 480 per year)", {40.0, 480.0}),
                 ("ZAR", "R 1 234.56 per month", {1234.56}),
                 ("ZAR", "R99.00 or 1500 ZAR", {99.0, 1500.0}),
                 ("INR", "\u20b91,499 per month", {1499.0}),
                 ("INR", "Rs. 499 / Rs 2,49,000 / INR 12.5", {499.0, 249000.0, 12.5}),
                 ("JPY", "JPY 1,500 per month", {1500.0}),
                 ("CHF", "CHF 1,500 per month", {1500.0, 1.5}),
                 ("usd", "$5", {5.0}),
                 ("USD", "$1,234,567", {1234567.0}))
        for currency, text, want in cases:
            with self.subTest(currency=currency, text=text):
                self.assertEqual(check_prices._amounts(text, currency), want)

    def test_other_currencies_are_not_matched(self):
        cases = (("USD", "\u20ac25.00 per month"), ("USD", "CA$25.00 or A$25"), ("USD", "25.00 EUR"),
                 ("EUR", "$25.00"), ("GBP", "\u20ac25"), ("ZAR", "EUR 25"), ("ZAR", "Rs 25"),
                 ("INR", "R 25"), ("JPY", "$25"), ("", "$25"), (None, "$25"), ("USD", "25.00"), ("USD", ""))
        for currency, text in cases:
            with self.subTest(currency=currency, text=text):
                self.assertEqual(check_prices._amounts(text, currency), set())

    def test_neighbouring_amounts_keep_their_own_currency(self):
        self.assertEqual(check_prices._amounts("\u20ac10 $20", "USD"), {20.0})
        self.assertEqual(check_prices._amounts("\u20ac10 $20", "EUR"), {10.0})

    def test_leading_zero_is_never_thousands_grouped(self):
        for number in ("0.023", "0,023", "0.500", "00,123"):
            with self.subTest(number=number):
                self.assertEqual(check_prices._values(number), {float(number.replace(",", "."))})
        self.assertEqual(check_prices._amounts("$0.023 per GB-month", "USD"), {0.023})
        self.assertEqual(check_prices._amounts("0,023 \u20ac pro GB", "EUR"), {0.023})
        self.assertEqual(check_prices._values("1,023"), {1023.0, 1.023})  # other heads stay ambiguous
        self.assertEqual(check_prices._values("10.000"), {10000.0, 10.0})

    def test_scientific_notation_is_rejected(self):
        for text in ("$1.2e-5 per request", "$1.2E5", "$5e3", "USD 1,2e+3", "1.2e-5 USD", "1.5e3 USD", "2E-7 USD"):
            with self.subTest(text=text):
                self.assertEqual(check_prices._amounts(text, "USD"), set())
        self.assertEqual(check_prices._amounts("$5 each, $7 extra", "USD"), {5.0, 7.0})
        self.assertEqual(check_prices._amounts("Tier e3 USD, 9 USD", "USD"), {3.0, 9.0})

    def test_dollar_currencies_need_their_prefix(self):
        prefixed = {"AUD": "A$", "CAD": "C$", "SGD": "S$", "NZD": "NZ$", "HKD": "HK$"}
        for currency, mark in prefixed.items():
            with self.subTest(currency=currency):
                self.assertEqual(check_prices._amounts(f"{mark}25.00 per month", currency), {25.0})
                self.assertEqual(check_prices._amounts(f"1,234.50 {currency}", currency), {1234.5})
                self.assertEqual(check_prices._amounts("$25.00 per month", currency), set())
                self.assertEqual(check_prices._amounts("US$25.00 per month", currency), set())
                self.assertEqual(check_prices._amounts(f"{mark}25.00 per month", "USD"), set())
                for other, other_mark in prefixed.items():
                    if other != currency:
                        self.assertEqual(check_prices._amounts(f"{other_mark}25", currency), set())
        self.assertEqual(check_prices._amounts("$25 or US$30", "USD"), {25.0, 30.0})

    def test_yen(self):
        self.assertEqual(check_prices._amounts("\u00a51,500 per month", "JPY"), {1500.0})
        self.assertEqual(check_prices._amounts("\u00a5980 / 2000 JPY", "JPY"), {980.0, 2000.0})
        self.assertEqual(check_prices._amounts("\u00a5980", "USD"), set())

    def test_comma_only_groups_digits_in_comma_grouping_currencies(self):
        marks = {"USD": "$", "GBP": "\u00a3", "INR": "\u20b9", "AUD": "A$", "CAD": "C$", "SGD": "S$", "NZD": "NZ$",
                 "HKD": "HK$", "JPY": "\u00a5", "ZAR": "R"}
        self.assertEqual(set(marks), set(check_prices.COMMA_GROUPS))
        for currency, mark in marks.items():
            with self.subTest(currency=currency):
                self.assertEqual(check_prices._amounts(f"{mark}1,234 per month", currency), {1234.0})
                self.assertEqual(check_prices._amounts(f"1,234 {currency}", currency), {1234.0})
                self.assertEqual(check_prices._amounts(f"{mark}1,234.56", currency), {1234.56})
                self.assertEqual(check_prices._amounts(f"{mark}1,234,567", currency), {1234567.0})
                self.assertEqual(check_prices._amounts(f"{mark}10.000", currency), {10.0})
                self.assertEqual(check_prices._amounts(f"{mark}0.023", currency), {0.023})
                self.assertEqual(check_prices._amounts(f"{mark}0,023", currency), set())  # no valid reading
                self.assertEqual(check_prices._amounts(f"{mark}1.2.3", currency), set())
        self.assertEqual(check_prices._values("1,234", "USD"), {1234.0})

    def test_decimal_mark_stays_ambiguous_elsewhere(self):
        for currency, text in (("EUR", "\u20ac1,234"), ("EUR", "1,234 EUR"), ("CHF", "CHF 1,234"), ("SEK", "1,234 SEK")):
            with self.subTest(currency=currency, text=text):
                self.assertEqual(check_prices._amounts(text, currency), {1234.0, 1.234})
        self.assertEqual(check_prices._amounts("0,023 \u20ac", "EUR"), {0.023})
        self.assertEqual(check_prices._values("1,234"), {1234.0, 1.234})
        self.assertEqual(check_prices._values("1,234", "EUR"), {1234.0, 1.234})

    def test_unit_price_must_be_the_grouped_reading(self):
        for currency, page in (("USD", "Large host: $1,234 per month"), ("GBP", "Large host: \u00a31,234 per month")):
            with self.subTest(currency=currency):
                self.assertEqual(self.verify_page(page, currency=currency, unit_price=1234.0)["status"], "complete")
                wrong = self.verify_page(page, currency=currency, unit_price=1.234)
                self.assertEqual(wrong["entries"][0]["evidence_errors"],
                                 ["unit_price does not appear in the quoted excerpt"])
        self.assertEqual(self.verify_page("Host: 1,234 \u20ac", currency="EUR", unit_price=1.234)["status"], "complete")

    def test_default_currency_is_usd(self):
        self.assertEqual(check_prices._amounts("$1,234.50 and \u20ac9"), {1234.5})

    def verify_page(self, page, **fields):
        """Verify one entry against a temporary saved page."""
        with tempfile.TemporaryDirectory() as tmp:
            data = page.encode()
            (Path(tmp) / "page.html").write_bytes(data)
            entry = {**support.artifact("docker_postgres", "prices.json")["entries"][0], "page_path": "page.html",
                     "page_sha256": hashlib.sha256(data).hexdigest(), "price_excerpt": page, **fields}
            return check_prices.verify_prices({"entries": [entry]}, support.SINCE, tmp)

    def test_entry_verifies_in_its_own_currency(self):
        cases = (("EUR", 40.5, "Gro\u00dfer Host: 40,50 \u20ac pro Monat"),
                 ("GBP", 40.0, "Large host: \u00a340.00 per month"),
                 ("ZAR", 1234.56, "Large host: R 1 234.56 per month"),
                 ("INR", 1499.0, "Large host: \u20b91,499 per month"),
                 ("USD", 40.0, "Large host: 40.00 USD per month"))
        for currency, unit_price, page in cases:
            with self.subTest(currency=currency):
                result = self.verify_page(page, currency=currency, unit_price=unit_price)
                self.assertEqual(result["entries"][0]["evidence_errors"], [])
                self.assertEqual(result["status"], "complete")

    def test_amount_in_another_currency_is_not_the_unit_price(self):
        for currency, page in (("EUR", "Large host: $40.00 per month"), ("USD", "Large host: \u20ac40.00 per month"),
                               ("GBP", "Large host: 40.00 per month")):
            with self.subTest(currency=currency):
                result = self.verify_page(page, currency=currency, unit_price=40.0)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["entries"][0]["evidence_errors"],
                                 ["unit_price does not appear in the quoted excerpt"])


AZURE = ('{"BillingCurrency":"USD","Items":[{"currencyCode":"USD","retailPrice":0.0416,"unitPrice":0.0416,'
         '"armRegionName":"westeurope","effectiveStartDate":"2026-11-01T00:00:00Z","skuName":"B2s"}]}')
AWS = ('{"terms":{"OnDemand":{"ABC.123":{"priceDimensions":{"ABC.123.6YS6EN2CT7":{"unit":"Hrs",'
       '"pricePerUnit":{"USD":"0.0116000000","CNY":"0.0800000000"}}}}}}}')
BY_CURRENCY = '{"prices":[{"currency":"USD","amount":"1.00"},{"currency":"EUR","amount":"0.90"}]}'


class JsonFeedTests(unittest.TestCase):
    """A saved JSON feed has no currency symbols: the number is read as JSON and the file states the currency."""

    def verify_feed(self, feed, excerpt, unit_price, currency="USD", page_path="feed.json"):
        """Verify one entry quoting `excerpt` from `feed`, saved as page_path; return its evidence errors."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, page_path).write_text(feed)
            entry = {**support.artifact("rails_sidekiq", "prices.json")["entries"][0], "page_path": page_path,
                     "page_sha256": hashlib.sha256(feed.encode()).hexdigest(), "price_excerpt": excerpt,
                     "unit_price": unit_price, "currency": currency}
            return check_prices.verify_prices({"entries": [entry]}, support.SINCE, tmp)["entries"][0]["evidence_errors"]

    def test_fixture_feed_price_verifies(self):
        entry = support.artifact("rails_sidekiq", "prices.json")["entries"][0]
        self.assertTrue(entry["page_path"].endswith(".json"))
        self.assertNotIn("$", entry["price_excerpt"])
        self.assertEqual(verify("rails_sidekiq")["entries"][0]["evidence_errors"], [])

    def test_number_or_numeric_string_with_a_currency_key(self):
        self.assertEqual(self.verify_feed(AZURE, '"unitPrice":0.0416', 0.0416), [])
        self.assertEqual(self.verify_feed(BY_CURRENCY, '"amount":"0.90"', 0.9, "EUR"), [])
        # A currency key in a sibling block confirms a file that names no other currency.
        self.assertEqual(self.verify_feed('{"meta": {"currency": "EUR"}, "plans": [{"price": 4.51}]}',
                                          '"price": 4.51', 4.51, "EUR"), [])
        self.assertEqual(self.verify_feed('{"currency": "USD", "rate": 1.2e-05}', '"rate": 1.2e-05', 0.000012), [])

    def test_iso_code_used_as_a_key(self):
        self.assertEqual(self.verify_feed(AWS, '"USD":"0.0116000000"', 0.0116), [])
        self.assertEqual(self.verify_feed(AWS, '"CNY":"0.0800000000"', 0.08, "CNY"), [])

    def test_currency_the_file_does_not_state_for_that_price(self):
        error = "currency USD is not confirmed by a currency key or code in the saved JSON feed"
        self.assertEqual(self.verify_feed(AWS, '"CNY":"0.0800000000"', 0.08), [error])  # the price sits under CNY
        self.assertEqual(self.verify_feed(BY_CURRENCY, '"amount":"0.90"', 0.9), [error])  # 0.90 is the EUR amount
        self.assertEqual(self.verify_feed('{"plans": [{"price": 15}]}', '"price": 15', 15), [error])
        self.assertEqual(self.verify_feed('{"currency": "EUR", "price": 15}', '"price": 15', 15), [error])

    def test_number_must_be_a_json_value_in_the_excerpt(self):
        error = "unit_price does not appear in the quoted excerpt"
        feed = '{"currency": "USD", "sku": "m-15", "date": "2026-11-15", "ram": "15GB", "price": 15}'
        for excerpt in ('"sku": "m-15"', '"date": "2026-11-15"', '"ram": "15GB"', '"currency": "USD"'):
            with self.subTest(excerpt=excerpt):
                self.assertEqual(self.verify_feed(feed, excerpt, 15), [error])
        self.assertEqual(self.verify_feed(feed, '"price": 15', 15), [])
        self.assertEqual(self.verify_feed(AZURE, '"unitPrice":0.0416', 0.05), [error])

    def test_excerpt_must_still_be_in_the_saved_feed(self):
        self.assertEqual(self.verify_feed(AZURE, '"unitPrice":0.05', 0.05), ["price excerpt absent from saved page"])

    def test_feed_that_does_not_parse(self):
        self.assertEqual(self.verify_feed('{"currency": "USD", "price": 15,', '"price": 15', 15),
                         ["saved JSON feed does not parse"])

    def test_amount_with_a_currency_mark_in_a_feed_keeps_the_page_rule(self):
        self.assertEqual(self.verify_feed('{"plan": "Large", "price": "$40.00 per month"}', "$40.00 per month", 40), [])

    def test_html_rules_are_unchanged(self):
        page = '<pre>{"currency": "USD", "price": 0.5}</pre>'
        self.assertEqual(self.verify_feed(page, '"price": 0.5', 0.5, page_path="page.html"),
                         ["unit_price does not appear in the quoted excerpt"])
        self.assertEqual(self.verify_feed(page, '"price": 0.5', 0.5, page_path="feed.json"),
                         ["saved JSON feed does not parse"])


TIER_PAGE = ("<html><body><h1>Example queue pricing (test page, not a real vendor)</h1><table>"
             "<tr><td>First 1 million requests</td><td>$0.40 per million</td></tr>"
             "<tr><td>Next 9 million</td><td>$0.30 per million</td></tr>"
             "<tr><td>Over 10 million</td><td>$0.20 per million</td></tr></table></body></html>")


class TierTests(unittest.TestCase):
    """Every tier of a tiered price is checked against the saved page like a single price."""
    ALL = "First 1 million requests $0.40 per million Next 9 million $0.30 per million Over 10 million $0.20 per million"

    def errors(self, tiers, excerpt=ALL, **entry):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "queue.html").write_text(TIER_PAGE)
            price = {**support.artifact("docker_postgres", "prices.json")["entries"][0], "page_path": "queue.html",
                     "page_sha256": hashlib.sha256(TIER_PAGE.encode()).hexdigest(), "price_excerpt": excerpt,
                     "unit": "million requests", "tiers": tiers, **entry}
            del price["unit_price"]
            result = check_prices.verify_prices({"entries": [price]}, support.SINCE, tmp)
            self.assertEqual(result["status"] == "complete", not result["entries"][0]["evidence_errors"])
            return result["entries"][0]["evidence_errors"]

    def tiers(self, *prices):
        return [{"up_to": cap, "unit_price": price} for cap, price in zip((1, 10, None), prices)]

    def test_all_tiers_in_one_excerpt(self):
        self.assertEqual(self.errors(self.tiers(0.4, 0.3, 0.2)), [])

    def test_each_tier_may_quote_its_own_excerpt(self):
        tiers = self.tiers(0.4, 0.3, 0.2)
        for tier, quote in zip(tiers, ("$0.40 per million", "$0.30 per million", "$0.20 per million")):
            tier["price_excerpt"] = quote
        self.assertEqual(self.errors(tiers, excerpt="First 1 million requests"), [])

    def test_a_tier_price_the_page_does_not_show_fails_the_entry(self):
        self.assertEqual(self.errors(self.tiers(0.4, 0.25, 0.2)),
                         ["tiers[1].unit_price does not appear in the quoted excerpt"])
        tiers = self.tiers(0.4, 0.3, 0.2)
        tiers[2]["price_excerpt"] = "$0.20 per billion"
        self.assertEqual(self.errors(tiers), ["tiers[2] price excerpt absent from saved page"])
        tiers[2]["price_excerpt"] = "$0.30 per million"  # on the page, but it is another tier's price
        self.assertEqual(self.errors(tiers), ["tiers[2].unit_price does not appear in the quoted excerpt"])

    def test_tier_currency_must_match(self):
        self.assertEqual(self.errors(self.tiers(0.4, 0.3, 0.2), currency="EUR"),
                         [f"tiers[{i}].unit_price does not appear in the quoted excerpt" for i in range(3)])

    def test_tier_bounds_must_rise_and_only_the_last_may_be_open(self):
        tiers = self.tiers(0.4, 0.3, 0.2)
        tiers[1]["up_to"] = 1
        self.assertEqual(self.errors(tiers), ["tiers[1].up_to must be a number above the tier before it "
                                              "(only the last tier may be null)"])
        tiers[1]["up_to"] = None
        self.assertIn("only the last tier may be null", self.errors(tiers)[0])
        self.assertEqual(self.errors(self.tiers(0.4, 0.3)), [])  # a bounded last tier is allowed
        for bad in ([], "0.4", [0.4]):
            self.assertEqual(self.errors(bad), ["tiers must be a non-empty list of objects"])
        self.assertEqual(self.errors([{"up_to": None, "unit_price": "0.40"}]),
                         ["tiers[0].unit_price must be a finite nonnegative number"])

    def test_tiers_in_a_json_feed(self):
        feed = '{"currency": "USD", "rates": [{"upTo": 1000000, "price": 0.4}, {"upTo": null, "price": 0.2}]}'
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "feed.json").write_text(feed)
            price = {**support.artifact("rails_sidekiq", "prices.json")["entries"][0], "page_path": "feed.json",
                     "page_sha256": hashlib.sha256(feed.encode()).hexdigest(), "currency": "USD",
                     "price_excerpt": '"rates": [{"upTo": 1000000, "price": 0.4}, {"upTo": null, "price": 0.2}]',
                     "tiers": [{"up_to": 1000000, "unit_price": 0.4}, {"up_to": None, "unit_price": 0.2}]}
            self.assertEqual(check_prices.verify_prices({"entries": [price]}, support.SINCE, tmp)["status"], "complete")
            price["tiers"][1]["unit_price"] = 0.1
            self.assertEqual(check_prices.verify_prices({"entries": [price]}, support.SINCE, tmp)["entries"][0]
                             ["evidence_errors"], ["tiers[1].unit_price does not appear in the quoted excerpt"])


if __name__ == "__main__":
    unittest.main()
