"""fetch_prices: a bulk price feed is cut down to the records asked for; nothing is written on failure.

The feed below has the shape of an AWS offer file. Its SKUs and prices are invented for the tests.
"""
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
import unittest.mock
import urllib.parse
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
        self.assert_blocked("provider 'gcp' has no bulk feed here (supported: aws, azure); use --url", *SMALL, provider="gcp")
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


class StreamTests(Case):
    """The AWS feed is read a value at a time: memory follows one product, not the whole file."""

    def big_feed(self, products=3000):
        feed = {"formatVersion": "v1.0", "version": "20261101000000", "publicationDate": "2026-11-01T00:00:00Z",
                "products": {f"SKU{i:05d}": product(f"SKU{i:05d}", "Compute Instance", instanceType=f"z{i}.big",
                                                    operatingSystem="Linux") for i in range(products)},
                "terms": {"OnDemand": {f"SKU{i:05d}": term(f"SKU{i:05d}", ("0", "Inf", f"0.{i:05d}00000"))
                                       for i in range(products)},
                          "Reserved": {f"SKU{i:05d}": {"x": list(range(20))} for i in range(products)}},
                "attributesList": {"instanceType": [f"z{i}.big" for i in range(products)]}}
        return json.dumps(feed).encode()

    def test_buffer_stays_near_one_chunk_on_a_large_feed(self):
        data = self.big_feed()
        stream = fetch_prices.JsonStream(io.BytesIO(data), chunk=4096)
        records, _, meta = fetch_prices.aws_stream(stream, {"instancetype": "z2999.big"}, 20)
        self.assertEqual([r["sku"] for r in records], ["SKU02999"])
        self.assertEqual(meta["matched"], 1)
        self.assertIn("SKU02999.TESTTERM01", records[0]["terms"]["OnDemand"])
        self.assertGreater(len(data), 1_000_000)
        self.assertLess(stream.peak, 3 * 4096)

    def test_chunk_boundaries_anywhere_give_the_same_records(self):
        whole, _ = fetch_prices.aws_records(FEED, {"instancetype": "t9.small"})
        for chunk in (1, 2, 7, 64):
            with self.subTest(chunk=chunk):
                stream = fetch_prices.JsonStream(io.BytesIO(DATA), chunk=chunk)
                records, _, _ = fetch_prices.aws_stream(stream, {"instancetype": "t9.small"}, 20)
                self.assertEqual(records, whole)

    def test_download_is_hashed_whole_while_streaming(self):
        _, out, _ = self.run_main(*SMALL)
        (name,) = self.pages()
        extract = json.loads((self.out / "pages" / name).read_text())
        self.assertEqual(extract["feed_sha256"], hashlib.sha256(DATA).hexdigest())
        self.assertEqual((extract["publication_date"], extract["feed_version"]), ("2026-11-01T00:00:00Z", "20261101000000"))

    def test_terms_before_products_still_pair_up(self):
        feed = {"terms": FEED["terms"], "products": FEED["products"]}
        _, out, _ = self.run_main(*SMALL, download=lambda url: json.dumps(feed).encode())
        self.assertEqual([e["unit_price"] for e in json.loads(out)["entries"]], [0.0116])

    def test_broad_filter_keeps_at_most_max_records_plus_one(self):
        stream = fetch_prices.JsonStream(io.BytesIO(self.big_feed(500)))
        records, _, meta = fetch_prices.aws_stream(stream, {"operatingsystem": "linux"}, 5)
        self.assertEqual((len(records), meta["matched"]), (6, 500))

    def test_truncated_feed_is_not_json(self):
        code, _, err = self.run_main(*SMALL, download=lambda url: DATA[: len(DATA) // 2])
        self.assertEqual(code, 1)
        self.assertIn("is not JSON", err)


AZURE_PAGE_1 = {"BillingCurrency": "USD", "CustomerEntityType": "Retail", "Count": 2, "Items": [
    {"currencyCode": "USD", "tierMinimumUnits": 0.0, "retailPrice": 0.096, "unitPrice": 0.096,
     "armRegionName": "westeurope", "location": "EU West", "meterId": "11111111-aaaa", "meterName": "D2s v5",
     "productName": "Virtual Machines Dsv5 Series", "skuName": "D2s v5", "serviceName": "Virtual Machines",
     "skuId": "DZH318Z0BQPS/00TG", "unitOfMeasure": "1 Hour", "type": "Consumption", "armSkuName": "Standard_D2s_v5"},
    {"currencyCode": "USD", "tierMinimumUnits": 0.0, "retailPrice": 0.0577, "unitPrice": 0.0577,
     "armRegionName": "westeurope", "meterId": "11111111-aaaa", "meterName": "D2s v5",
     "productName": "Virtual Machines Dsv5 Series", "skuName": "D2s v5", "serviceName": "Virtual Machines",
     "skuId": "DZH318Z0BQPS/00TG", "unitOfMeasure": "1 Hour", "type": "Reservation", "armSkuName": "Standard_D2s_v5"},
], "NextPageLink": "https://prices.azure.com/api/retail/prices?$filter=x&$skip=100"}
AZURE_PAGE_2 = {"BillingCurrency": "USD", "Count": 1, "Items": [
    {"currencyCode": "USD", "tierMinimumUnits": 0.0, "retailPrice": 0.188, "unitPrice": 0.188,
     "armRegionName": "westeurope", "meterId": "22222222-bbbb", "meterName": "D2s v5",
     "productName": "Virtual Machines Dsv5 Series Windows", "skuName": "D2s v5", "serviceName": "Virtual Machines",
     "skuId": "DZH318Z0BQPS/00TH", "unitOfMeasure": "1 Hour", "type": "Consumption", "armSkuName": "Standard_D2s_v5"},
], "NextPageLink": None}
AZURE_TIERS = {"BillingCurrency": "USD", "Items": [
    {"currencyCode": "USD", "tierMinimumUnits": tier, "retailPrice": price, "armRegionName": "westeurope",
     "meterId": "33333333-cccc", "meterName": "Data Stored", "productName": "Blob Storage", "skuName": "Hot LRS",
     "serviceName": "Storage", "skuId": "DZH318Z0BJS8/0001", "unitOfMeasure": "1 GB/Month", "type": "Consumption",
     "armSkuName": ""} for tier, price in ((51200.0, 0.0177), (0.0, 0.0184), (512000.0, 0.017))],
    "NextPageLink": None}
AZURE_ARGS = ["--filter", "armSkuName=Standard_D2s_v5", "--filter", "meterName=D2s v5"]


class AzureTests(Case):
    def azure(self, *args, pages=(AZURE_PAGE_1, AZURE_PAGE_2), service="Virtual Machines"):
        responses = iter(json.dumps(page).encode() for page in pages)

        def download(url):
            self.urls.append(url)
            return next(responses)
        argv = ["--provider", "azure", "--service", service, "--region", "westeurope", "--out", str(self.out), *args]
        return support.run_main(lambda a: fetch_prices.main(a, download), argv)

    def test_filters_go_to_the_api_and_pages_are_followed(self):
        code, out, err = self.azure(*AZURE_ARGS)
        self.assertEqual((code, err), (0, ""))
        first = urllib.parse.unquote(self.urls[0])
        self.assertTrue(first.startswith("https://prices.azure.com/api/retail/prices?$filter="))
        self.assertIn("serviceName eq 'Virtual Machines' and armRegionName eq 'westeurope' and "
                      "armSkuName eq 'Standard_D2s_v5' and meterName eq 'D2s v5'", first)
        self.assertEqual(self.urls[1], AZURE_PAGE_1["NextPageLink"])
        entries = json.loads(out)["entries"]
        self.assertEqual(sorted(e["unit_price"] for e in entries), [0.096, 0.188])  # Consumption only
        self.assertEqual({(e["sku"], e["unit"], e["currency"]) for e in entries},
                         {("Standard_D2s_v5", "1 Hour", "USD")})

    def test_entries_verify_with_check_prices(self):
        _, out, _ = self.azure(*AZURE_ARGS)
        result = check_prices.verify_prices(json.loads(out), "2026-01-01T00:00:00Z", self.out / "pages")
        self.assertEqual([e["evidence_errors"] for e in result["entries"]], [[], []])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(json.loads(out)["entries"][0]["price_excerpt"], '"retailPrice": 0.096')

    def test_other_filters_match_the_returned_items(self):
        _, out, _ = self.azure(*AZURE_ARGS, "--filter", "productName=Virtual Machines Dsv5 Series Windows")
        self.assertEqual([e["unit_price"] for e in json.loads(out)["entries"]], [0.188])
        _, out, _ = self.azure(*AZURE_ARGS, "--filter", "type=Reservation")
        self.assertEqual([e["unit_price"] for e in json.loads(out)["entries"]], [0.0577])

    def test_tiers_from_tier_minimum_units(self):
        code, out, _ = self.azure("--filter", "meterName=Data Stored", pages=(AZURE_TIERS,), service="Storage")
        (entry,) = json.loads(out)["entries"]
        self.assertEqual([(t["up_to"], t["unit_price"]) for t in entry["tiers"]],
                         [(51200.0, 0.0184), (512000.0, 0.0177), (None, 0.017)])
        result = check_prices.verify_prices(json.loads(out), "2026-01-01T00:00:00Z", self.out / "pages")
        self.assertEqual(result["entries"][0]["evidence_errors"], [])

    def test_next_page_off_the_api_is_not_followed(self):
        page = {**AZURE_PAGE_1, "NextPageLink": "https://evil.example.com/prices?$skip=100"}
        code, out, err = self.azure(*AZURE_ARGS, pages=(page,))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("is not on https://prices.azure.com/api/retail/prices; not followed", err)
        self.assertEqual(self.pages(), [])

    def test_nothing_returned_is_blocked(self):
        code, _, err = self.azure(*AZURE_ARGS, pages=({"Items": [], "NextPageLink": None},))
        self.assertEqual(code, 1)
        self.assertIn("no record at https://prices.azure.com/api/retail/prices", err)

    def test_response_that_is_not_retail_prices(self):
        code, _, err = self.azure(*AZURE_ARGS, pages=({"error": "throttled"},))
        self.assertEqual(code, 1)
        self.assertIn("has no Items list", err)


PAGE = (b"<html><body><h1>Example Cloud pricing</h1><table><tr><td>m9.large</td>"
        b"<td>$0.0416 per hour</td></tr></table></body></html>")
SNAP = ["--url", "https://cloud.example.com/pricing/compute", "--id", "example-m9-large", "--region", "eu-1",
        "--sku", "m9.large", "--unit", "hour", "--currency", "USD", "--price", "0.0416",
        "--excerpt", "$0.0416 per hour"]


class UrlModeTests(Case):
    def snap(self, *args, page=PAGE):
        def download(url):
            self.urls.append(url)
            return page
        return support.run_main(lambda a: fetch_prices.main(a, download), [*args, "--out", str(self.out)])

    def test_page_is_saved_and_the_entry_passes_check_prices(self):
        code, out, err = self.snap(*SNAP)
        self.assertEqual((code, err), (0, ""))
        (entry,) = json.loads(out)["entries"]
        (name,) = self.pages()
        sha = hashlib.sha256(PAGE).hexdigest()
        self.assertEqual(name, f"example-m9-large-{sha[:8]}.html")
        self.assertEqual((self.out / "pages" / name).read_bytes(), PAGE)  # saved unchanged
        self.assertEqual((entry["page_path"], entry["page_sha256"], entry["unit_price"]), (name, sha, 0.0416))
        self.assertRegex(entry["fetched_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        (self.out / "prices.json").write_text(out)
        code, printed, _ = support.run_main(check_prices.main,
                                            [str(self.out / "prices.json"), "--since", "2026-01-01T00:00:00Z"])
        self.assertEqual(code, 0, printed)
        self.assertIn("example-m9-large: verified_live (ok)", printed)

    def test_json_response_is_saved_as_json(self):
        body = json.dumps({"currency": "EUR", "prices": [{"sku": "vm-2", "unitPrice": 0.0512}]}).encode()
        args = [*SNAP[:-6], "--currency", "EUR", "--price", "0.0512", "--excerpt", '"unitPrice": 0.0512']
        code, out, _ = self.snap(*args, page=body)
        self.assertEqual(code, 0)
        (name,) = self.pages()
        self.assertTrue(name.endswith(".json"))
        result = check_prices.verify_prices(json.loads(out), "2026-01-01T00:00:00Z", self.out / "pages")
        self.assertEqual(result["entries"][0]["evidence_errors"], [])

    def assert_blocked(self, fragment, *args, page=PAGE):
        code, out, err = self.snap(*args, page=page)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(fragment, err)
        self.assertEqual(self.pages(), [])

    def test_excerpt_must_be_on_the_page(self):
        args = [*SNAP[:-1], "$0.0416 an hour"]
        self.assert_blocked("is not on the page", *args)

    def test_price_must_be_in_the_excerpt(self):
        args = [a if a != "0.0416" else "0.05" for a in SNAP]
        self.assert_blocked("unit_price does not appear in the quoted excerpt", *args)

    def test_currency_must_match_the_excerpt(self):
        args = [a if a != "USD" else "EUR" for a in SNAP]
        self.assert_blocked("must show 0.0416 in EUR", *args)

    def test_page_over_2_mb_is_not_saved(self):
        self.assert_blocked("is larger than 2,000,000 bytes", *SNAP, page=PAGE + b" " * 2_000_000)

    def test_real_download_stops_reading_at_the_cap(self):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"x" * 11
        with unittest.mock.patch("urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(fetch_prices.Blocked, "larger than 10 bytes"):
                fetch_prices.download("https://cloud.example.com/p", 10)
        response.__enter__.return_value.read.assert_called_with(11)

    def test_bad_arguments_exit_2(self):
        for args, fragment in (([*SNAP[:2]], "--url needs --id"),
                               ([a if a != "https://cloud.example.com/pricing/compute" else "ftp://x" for a in SNAP],
                                "is not an http(s) URL"),
                               ([a if a != "USD" else "dollars" for a in SNAP], "is not an ISO code"),
                               ([a if a != "example-m9-large" else "../up" for a in SNAP], "--id")):
            with self.subTest(fragment=fragment):
                code, out, err = self.snap(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(fragment, err)
                self.assertEqual(self.urls, [])
        with self.assertRaises(SystemExit) as exit_, contextlib.redirect_stderr(io.StringIO()) as err:
            fetch_prices.main([*SNAP, "--provider", "aws", "--out", str(self.out)], lambda url: PAGE)
        self.assertEqual(exit_.exception.code, 2)
        self.assertIn("not allowed with argument", err.getvalue())
