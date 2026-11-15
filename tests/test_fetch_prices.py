"""fetch_prices: a bulk price feed is cut down to the records asked for; nothing is written on failure.

The feed below has the shape of an AWS offer file. Its SKUs and prices are invented for the tests.
"""
import hashlib
import json
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

import support
import capacity_calc
import check_prices
import fetch_prices

URL = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/ExampleCompute/current/us-east-1/index.json"


def product(sku, family, **attributes):
    return {"sku": sku, "productFamily": family, "attributes": attributes}


def term(sku, *steps, unit="Hrs"):
    """One on-demand offer term; steps are (beginRange, endRange, USD amount as the feed writes it)."""
    return {f"{sku}.TESTTERM01": {"offerTermCode": "TESTTERM01", "sku": sku, "priceDimensions": {
        f"{sku}.TESTTERM01.{i}": {"unit": unit, "beginRange": begin, "endRange": end,
                                  "description": f"test rate {i} for {sku}", "pricePerUnit": {"USD": amount}}
        for i, (begin, end, amount) in enumerate(steps)}}}


FEED = {
    "formatVersion": "v1.0", "offerCode": "ExampleCompute", "version": "20261101000000",
    "publicationDate": "2026-11-01T00:00:00Z",
    "products": {
        "SKUSMALL": product("SKUSMALL", "Compute Instance", instanceType="t9.small", operatingSystem="Linux"),
        "SKUWIN": product("SKUWIN", "Compute Instance", instanceType="t9.small", operatingSystem="Windows"),
        "SKULARGE": product("SKULARGE", "Compute Instance", instanceType="t9.large", operatingSystem="Linux"),
        "SKUREQ": product("SKUREQ", "Requests", group="Example-Requests"),
    },
    "terms": {"OnDemand": {
        "SKUSMALL": term("SKUSMALL", ("0", "Inf", "0.0116000000")),
        "SKUWIN": term("SKUWIN", ("0", "Inf", "0.0208000000")),
        "SKULARGE": term("SKULARGE", ("0", "Inf", "0.0832000000")),
        # Listed out of order on purpose: the feed does not promise an order.
        "SKUREQ": term("SKUREQ", ("1000000", "Inf", "0.0000002000"), ("0", "1000000", "0.0000004000"),
                       unit="Requests"),
    }, "Reserved": {"SKUSMALL": {"ignored": True}}},
}
DATA = json.dumps(FEED).encode()
NOW = datetime(2026, 11, 15, 9, 30, tzinfo=timezone.utc)
SMALL = ["--filter", "instanceType=t9.small", "--filter", "operatingSystem=linux"]


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.urls = []

    def download(self, url):
        self.urls.append(url)
        return DATA

    def run_main(self, *args, download=None, service="ExampleCompute", provider="aws"):
        argv = ["--provider", provider, "--service", service, "--region", "us-east-1", "--out", str(self.out), *args]
        return support.run_main(lambda a: fetch_prices.main(a, download or self.download), argv)

    def pages(self):
        return sorted(p.name for p in (self.out / "pages").iterdir()) if (self.out / "pages").exists() else []


class FetchTests(Case):
    def test_extract_holds_only_the_matching_records(self):
        code, out, err = self.run_main(*SMALL)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.urls, [URL])
        (name,) = self.pages()
        text = (self.out / "pages" / name).read_text()
        extract = json.loads(text)
        self.assertEqual([r["sku"] for r in extract["records"]], ["SKUSMALL"])
        self.assertEqual(extract["records"][0]["product"], FEED["products"]["SKUSMALL"])
        self.assertEqual(extract["records"][0]["terms"], {"OnDemand": FEED["terms"]["OnDemand"]["SKUSMALL"]})
        self.assertEqual(extract["source_url"], URL)
        self.assertEqual(extract["feed_sha256"], hashlib.sha256(DATA).hexdigest())
        self.assertRegex(extract["fetched_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        for other in ("SKUWIN", "SKULARGE", "SKUREQ", "0.0208000000", "Reserved"):
            self.assertNotIn(other, text)
        self.assertLess(len(text), len(DATA))

    def test_printed_entries_are_ready_for_prices_json(self):
        _, out, _ = self.run_main(*SMALL)
        (entry,) = json.loads(out)["entries"]
        (name,) = self.pages()
        self.assertEqual(entry["unit_price"], 0.0116)
        self.assertEqual((entry["sku"], entry["unit"], entry["currency"], entry["region"]),
                         ("SKUSMALL", "Hrs", "USD", "us-east-1"))
        self.assertEqual((entry["source_url"], entry["page_path"]), (URL, name))
        self.assertEqual(entry["page_sha256"], hashlib.sha256((self.out / "pages" / name).read_bytes()).hexdigest())
        self.assertEqual(entry["price_excerpt"], '"USD": "0.0116000000"')
        self.assertEqual(entry["status"], "unverified")  # check_prices.py decides, not the fetcher
        self.assertIn("is an extract", entry["note"])
        self.assertIn(hashlib.sha256(DATA).hexdigest(), entry["note"])

    def test_entries_verify_against_the_saved_extract(self):
        for args in (SMALL, ["--filter", "group=Example-Requests"], ["--filter", "productFamily=Compute Instance"]):
            with self.subTest(args=args):
                _, out, _ = self.run_main(*args)
                result = check_prices.verify_prices(json.loads(out), "2026-01-01T00:00:00Z", self.out / "pages")
                self.assertEqual([e["evidence_errors"] for e in result["entries"]], [[]] * len(result["entries"]))
                self.assertEqual(result["status"], "complete")

    def test_rate_that_changes_with_volume_becomes_tiers(self):
        _, out, _ = self.run_main("--filter", "group=Example-Requests")
        (entry,) = json.loads(out)["entries"]
        self.assertNotIn("unit_price", entry)
        self.assertEqual(entry["tiers"], [
            {"up_to": 1000000.0, "unit_price": 4e-07, "price_excerpt": '"USD": "0.0000004000"'},
            {"up_to": None, "unit_price": 2e-07, "price_excerpt": '"USD": "0.0000002000"'}])
        self.assertEqual(capacity_calc._tiers(entry), entry["tiers"])  # the calculator bills them as they are

    def test_filters_match_sku_and_ignore_case(self):
        _, out, _ = self.run_main("--filter", "SKU=skularge")
        self.assertEqual([e["sku"] for e in json.loads(out)["entries"]], ["SKULARGE"])
        _, out, _ = self.run_main("--filter", "INSTANCETYPE=T9.SMALL")
        self.assertEqual(sorted(e["sku"] for e in json.loads(out)["entries"]), ["SKUSMALL", "SKUWIN"])

    def test_fetch_time_is_now_in_utc(self):
        result = fetch_prices.fetch("aws", "ExampleCompute", "us-east-1", {"sku": "SKUSMALL"}, self.out,
                                    download=self.download, now=NOW)
        self.assertEqual(result["entries"][0]["fetched_at"], "2026-11-15T09:30:00Z")

    def test_aws_feed_url(self):
        self.assertEqual(fetch_prices.aws_url("AmazonEC2", "eu-west-1"),
                         "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/eu-west-1/index.json")


class BlockedTests(Case):
    """Every failure prints the blocker, exits non-zero and writes nothing."""

    def assert_blocked(self, fragment, *args, **kwargs):
        code, out, err = self.run_main(*args, **kwargs)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("blocked: ", err)
        self.assertIn(fragment, err)
        self.assertIn("No price was written.", err)
        self.assertEqual(self.pages(), [])

    def test_network_failure(self):
        def offline(url):
            raise fetch_prices.Blocked(f"could not download {url}: <urlopen error [Errno 8] nodename nor servname>")
        self.assert_blocked(f"could not download {URL}", *SMALL, download=offline)

    def test_real_download_reports_an_unreachable_url_as_a_blocker(self):
        for url in ("file:///nonexistent/index.json", "http://127.0.0.1:9/index.json", "not a url"):
            with self.subTest(url=url):
                with self.assertRaisesRegex(fetch_prices.Blocked, "could not download"):
                    fetch_prices.download(url)

    def test_http_error_from_the_real_download(self):
        error = fetch_prices.urllib.error.HTTPError(URL, 403, "Forbidden", None, None)
        with unittest.mock.patch("urllib.request.urlopen", side_effect=error):
            self.assert_blocked("HTTP Error 403: Forbidden", *SMALL, download=fetch_prices.download)

    def test_feed_that_is_not_json(self):
        self.assert_blocked("is not JSON", *SMALL, download=lambda url: b"<html>Access denied</html>")
        self.assert_blocked("not an AWS offer file", *SMALL, download=lambda url: b'{"message": "throttled"}')

    def test_no_matching_record_lists_the_values_the_feed_has(self):
        self.assert_blocked("no record at", "--filter", "instanceType=t9.medium")
        _, _, err = self.run_main("--filter", "instanceType=t9.medium", "--filter", "colour=blue")
        self.assertIn("instancetype: t9.large, t9.small", err)
        self.assertIn("colour: no such field", err)

    def test_too_many_matches_are_not_saved(self):
        self.assert_blocked("2 records match; narrow the filters to at most 1",
                            "--filter", "instanceType=t9.small", "--max-records", "1")

    def test_record_without_an_on_demand_price(self):
        feed = json.loads(DATA)
        feed["terms"]["OnDemand"].pop("SKUSMALL")
        self.assert_blocked("no on-demand price", *SMALL, download=lambda url: json.dumps(feed).encode())

    def test_price_that_is_not_a_number_is_not_guessed(self):
        feed = json.loads(DATA)
        (dimension,) = feed["terms"]["OnDemand"]["SKUSMALL"]["SKUSMALL.TESTTERM01"]["priceDimensions"].values()
        dimension["pricePerUnit"] = {"USD": "call us"}
        self.assert_blocked("not a number", *SMALL, download=lambda url: json.dumps(feed).encode())

    def test_provider_without_a_feed(self):
        self.assert_blocked("provider 'gcp' has no bulk feed here (supported: aws)", *SMALL, provider="gcp")
        self.assertEqual(self.urls, [])

    def test_bad_arguments_exit_2(self):
        for args, kwargs in ((["--filter", "instanceType"], {}), (["--filter", "=x"], {}),
                             (SMALL, {"service": "../../etc"}), (SMALL, {"service": "a/b"})):
            with self.subTest(args=args, kwargs=kwargs):
                code, out, err = self.run_main(*args, **kwargs)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("error: ", err)
                self.assertEqual(self.urls, [])


class ProviderTests(Case):
    def test_another_provider_plugs_into_the_table(self):
        def records(feed, filters):
            return [{"sku": "vm-1", "price": feed["price"]}], {}

        def rates(record):
            return [{"sku": record["sku"], "rate": "list", "unit": "hour", "currency": "EUR",
                     "description": "example", "steps": [(0.0, None, record["price"]["EUR"])]}]

        other = {"url": lambda service, region: f"https://prices.example.com/{service}/{region}.json",
                 "records": records, "rates": rates}
        with unittest.mock.patch.dict(fetch_prices.PROVIDERS, {"example": other}):
            code, out, _ = self.run_main("--filter", "sku=vm-1", provider="example", service="vm",
                                         download=lambda url: b'{"price": {"EUR": "0.0450"}}')
        (entry,) = json.loads(out)["entries"]
        self.assertEqual((code, entry["unit_price"], entry["currency"]), (0, 0.045, "EUR"))
        self.assertEqual(entry["source_url"], "https://prices.example.com/vm/us-east-1.json")
        result = check_prices.verify_prices({"entries": [entry]}, "2026-01-01T00:00:00Z", self.out / "pages")
        self.assertEqual(result["entries"][0]["evidence_errors"], [])


if __name__ == "__main__":
    unittest.main()
