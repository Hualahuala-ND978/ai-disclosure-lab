import unittest

from first_ai_call import filing_evidence
from passage_filter import passage_exclusion_reason


class PassageFilterTest(unittest.TestCase):
    def test_jpmorgan_page_footer_is_excluded(self):
        row = {"text": "JPMorgan Chase & Co./2022 Form 10-K | 43"}
        self.assertEqual(passage_exclusion_reason(row, "JPMORGAN CHASE & CO"), 1)
        self.assertIsNone(passage_exclusion_reason({"text": "JPMorgan Chase & Co. reported its results."},
                                                   "JPMORGAN CHASE & CO"))

    def test_exhibit_index_requires_both_signals(self):
        self.assertEqual(passage_exclusion_reason({
            "text": "10.2 | Support Agreement ... (incorporated by reference to ...)"
        }), 2)
        self.assertIsNone(passage_exclusion_reason({
            "text": "The financial statements in the Annual Report are incorporated herein by reference."
        }))

    def test_short_liability_data_row_is_retained(self):
        row = {"text": "Total current liabilities | 5,466,312 | 4,586,657"}
        self.assertIsNone(passage_exclusion_reason(row))
        self.assertIsNone(passage_exclusion_reason({"text": "2024 | 1,097 | 862"}))
        self.assertIsNone(passage_exclusion_reason({"text": "3,502 | 3,017 | (5,685)"}))

    def test_specific_pension_column_headers_are_retained(self):
        self.assertIsNone(passage_exclusion_reason({
            "text": "Year | Pension Benefits | Health Care and Life"
        }))

    def test_period_only_header_is_excluded(self):
        self.assertEqual(passage_exclusion_reason({
            "text": "Year ended December 31 | 2022 | 2021"
        }), 3)
        self.assertEqual(passage_exclusion_reason({"text": "$ | 43"}), 3)

    def test_filter_precedes_both_ranking_pools_and_preserves_source_records(self):
        report = {"id": "filing", "company": "Example Company", "form": "10-K",
                  "report_period_end": "2022-12-31"}
        raw = (
            {"id": "p1", "text": "10.2 | Total current liabilities (incorporated by reference to filings)",
             "table_label": "Total current liabilities", "table_context": ["2022"],
             "source_url": "https://example.com#p1"},
            {"id": "p2", "text": "Total current liabilities | 1,250 | 1,554",
             "table_label": "Total current liabilities", "table_context": ["2022 | 2021"],
             "source_url": "https://example.com#p2"},
        )
        with self.assertLogs("first_ai_call", level="DEBUG") as records:
            result = filing_evidence("", report, "total current liabilities", question="What is the amount?",
                                     passages=raw)
        self.assertIn("片段 p2", result)
        self.assertIn("2022 | 2021", result)
        self.assertNotIn("片段 p1", result)
        self.assertIn("rule=2", records.output[0])
        self.assertEqual(len(raw), 2)
        self.assertNotIn("表格上下文", raw[1]["text"])


if __name__ == "__main__":
    unittest.main()
