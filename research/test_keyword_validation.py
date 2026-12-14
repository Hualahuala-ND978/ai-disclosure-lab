"""Replay v0 keyword outputs without making API requests."""
import unittest
from unittest.mock import patch

from first_ai_call import normalize_keywords, request_keywords, valid_keywords

V0_REJECTED = (
    'Boeing revenue product categories service categories 20% FY2022',
    'Boeing FY2022 revenue product categories service categories 20%',
    'Johnson & Johnson gross margin FY2022 10-K changes',
    'Johnson & Johnson gross margin FY2022 drivers 10-K',
    'Johnson & Johnson gross margin FY2022 drivers',
    'Johnson & Johnson FY2022 inventory turnover ratio inventory sold meaningful',
    'Johnson & Johnson inventory turnover ratio FY2022 inventory management',
    'Johnson & Johnson inventory turnover FY2022 conventional inventory management meaningful',
    'Johnson & Johnson FY2022 financials high growth company',
    'Johnson & Johnson FY2022 high growth financials',
    '3M 2022 segment growth M&A impact dragged down overall growth',
    '3M 2022 segment organic growth M&A impact dragged down overall growth',
    '3M 2022 segment growth M&A impact dragged down overall growth',
    'fixed asset turnover ratio FY2019 revenue average PP&E FY2018 FY2019 Activision Blizzard',
    'fixed asset turnover ratio FY2019 revenue average PP&E Activision Blizzard 2019 10-K',
    'fixed asset turnover ratio FY2019 revenue average PP&E fixed asset turnover Activision Blizzard 2019 10-K',
    'FY2017 return on assets ROA net income average total assets balance sheet P&L statement',
    'FY2017 return on assets ROA net income average total assets balance sheet P&L statement',
    '3M FY2018 net PP&E balance sheet USD billions',
    '3M FY2018 net PP&E balance sheet net property plant equipment USD billions',
    'CVS Health fixed asset turnover FY2018 PP&E revenue 10-K',
    'CVS Health FY2018 fixed asset turnover ratio revenue average PP&E 2018 2017 10-K',
    'CVS Health 2018 fixed asset turnover ratio revenue PP&E average annual report 10-K',
    'Amazon FY2017 days payable outstanding DPO accounts payable COGS inventory balance sheet P&L 10-K 2017',
    'Walmart FY2018 FY2020 unadjusted EBITDA margin depreciation amortization cash flow statement P&L statement',
    'Kraft Heinz FY2019 inventory turnover ratio COGS average inventory balance sheet P&L 10-K',
    'Kraft Heinz FY2019 inventory turnover ratio 10-K inventory COGS average inventory balance sheet P&L',
)

def model_reply(text, status="completed"):
    return {"status": status, "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


class KeywordValidationTest(unittest.TestCase):
    def test_v0_outputs(self):
        for raw in V0_REJECTED:
            with self.subTest(raw=raw), patch("first_ai_call.send_payload", return_value=model_reply(raw)):
                self.assertFalse(valid_keywords(raw))
                actual = request_keywords("What was the revenue?", "unused")
                expected = " ".join(raw.replace("&", " and ").replace("%", " percent ").split())
                self.assertEqual(actual, expected)
                self.assertTrue(valid_keywords(actual))

    def test_punctuation_keeps_word_boundaries(self):
        self.assertEqual(normalize_keywords("net/revenue 3,500 U.S."), "net revenue 3500 U S")

    def test_invalid_conversion_falls_back_and_logs(self):
        for raw, status in (("%% --", "completed"), ("revenue " * 25, "completed"), ("cash", "incomplete")):
            with self.subTest(raw=raw), patch("first_ai_call.send_payload", return_value=model_reply(raw, status)):
                with self.assertLogs("first_ai_call", level="WARNING") as logs:
                    actual = request_keywords("What was Boeing revenue in FY2022?", "unused")
                self.assertIn("boeing revenue", actual)
                self.assertTrue(valid_keywords(actual))
                self.assertIn("发生了回退", logs.output[0])


if __name__ == "__main__":
    unittest.main()
