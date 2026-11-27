"""Run with:  python -m unittest discover tests"""
import json
import unittest
from datetime import date
from pathlib import Path

from email_pricing_automation.extractor import RuleBasedExtractor, parse_llm_response
from email_pricing_automation.models import Category, RawRequest
from email_pricing_automation.pipeline import Pipeline
from email_pricing_automation.price_api import MockPriceAPI, PriceClient
from email_pricing_automation.rules import normalise, parse_date, parse_weight_kg

TODAY = date(2026, 10, 12)
EMAILS = json.loads((Path(__file__).resolve().parent.parent / "data" / "emails.json").read_text())["emails"]


def run(**api_kwargs):
    api = MockPriceAPI(today=TODAY, **api_kwargs)
    pipe = Pipeline(RuleBasedExtractor(), PriceClient(api, max_attempts=3), today=TODAY)
    results = {r["email_id"]: r for r in (pipe.process(e) for e in sorted(EMAILS, key=lambda e: e["received_at"]))}
    return results, pipe, api


class SampleEmails(unittest.TestCase):
    """Expected outcome for every email in the brief."""

    def setUp(self):
        self.r, self.pipe, self.api = run()

    def test_1_complete_request_is_quoted_with_example_price(self):
        self.assertEqual(self.r["1"]["state"], "quoted")
        self.assertEqual(self.r["1"]["price_calls"][0]["response"]["price"], 1840.00)

    def test_1_duplicate_is_ignored_without_second_price_call(self):
        self.assertEqual(self.r["1-dup"]["decision"]["action"], "ignore_duplicate")
        self.assertEqual(self.api.calls, 4)  # 1 + 2 (email 4) + 1 (email 3), none for the duplicate

    def test_2_vague_and_incomplete_asks_customer_in_english(self):
        self.assertEqual(self.r["2"]["decision"]["action"], "ask_customer")
        self.assertIn("weight", self.r["2"]["outbound"]["body"])
        self.assertTrue(self.r["2"]["outbound"]["body"].startswith("Hello"))

    def test_3_reply_is_merged_and_priced(self):
        self.assertEqual(self.r["3"]["classification"]["category"], "clarification_reply")
        self.assertEqual(self.r["3"]["case_id"], self.r["2"]["case_id"])
        self.assertEqual(self.r["3"]["state"], "quoted")

    def test_4_two_requests_one_answer(self):
        self.assertEqual(len(self.r["4"]["price_calls"]), 2)
        self.assertEqual(self.r["4"]["outbound"]["body"].count("EUR"), 2)

    def test_5_invoice_goes_to_accounting(self):
        self.assertEqual(self.r["5"]["decision"]["action"], "handover_to_human")
        self.assertEqual(self.r["5"]["handover_queue"], "accounting")

    def test_6_reference_to_last_time_is_not_guessed(self):
        self.assertEqual(self.r["6"]["decision"]["action"], "ask_customer")
        self.assertNotIn("price_calls", self.r["6"])
        self.assertIn("Linz → Antwerpen", self.r["6"]["outbound"]["body"])  # offered as a question


class PriceServiceFailures(unittest.TestCase):
    def test_single_503_is_recovered_by_retry(self):
        r, _, _ = run(fail_calls={2})
        self.assertEqual(r["4"]["state"], "quoted")
        self.assertEqual([a["status"] for a in r["4"]["price_calls"][0]["attempts"]], [503, 200])

    def test_outage_parks_requests_and_never_invents_a_price(self):
        r, pipe, api = run(outage=True)
        for eid in ("1", "3", "4"):
            self.assertEqual(r[eid]["state"], "pricing_deferred")
            self.assertIsNone(r[eid]["outbound"])
        api.outage = False
        self.assertTrue(all(x["state"] == "quoted" for x in pipe.retry_deferred()))

    def test_partial_failure_holds_whole_answer(self):
        r, _, _ = run(fail_calls={3, 4, 5})
        self.assertEqual(r["4"]["state"], "pricing_deferred")
        self.assertIsNone(r["4"]["outbound"])

    def test_400_is_not_retried(self):
        client = PriceClient(MockPriceAPI(today=TODAY))
        res = client.get_price({"from": "Linz", "to": "Atlantis", "pickupDate": "2026-10-14", "weightKg": 1000}, TODAY)
        self.assertFalse(res.ok)
        self.assertEqual(len(res.attempts), 1)
        self.assertEqual(res.error_status, 400)


class Rules(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(parse_date("14.10.", TODAY), date(2026, 10, 14))
        self.assertEqual(parse_date("05.01.", date(2026, 12, 20)), date(2027, 1, 5))
        self.assertIsNone(parse_date("31.02.", TODAY))

    def test_weights(self):
        self.assertEqual(parse_weight_kg("24 t"), 24000)
        self.assertEqual(parse_weight_kg("8500 kg"), 8500)
        self.assertEqual(parse_weight_kg("12,5 t"), 12500)

    def test_overweight_and_past_dates_are_flagged(self):
        req = normalise(RawRequest(origin="Linz", destination="Graz", pickup_date="01.10.", weight="30 t"), TODAY)
        self.assertEqual(len(req.issues), 2)


class LLMParsing(unittest.TestCase):
    def test_tool_use_response_is_parsed(self):
        fake = {"content": [{"type": "tool_use", "name": "record_email_analysis", "input": {
            "category": "price_request", "language": "de", "refers_to_previous": False, "confidence": 0.93,
            "notes": [], "requests": [{"origin": "Linz", "destination": "Antwerpen", "pickup_date": "14.10.",
                                       "pickup_hint": None, "weight": "24 t"}]}}]}
        ex = parse_llm_response(fake)
        self.assertEqual(ex.category, Category.PRICE_REQUEST)
        self.assertEqual(ex.requests[0].weight, "24 t")


if __name__ == "__main__":
    unittest.main()
