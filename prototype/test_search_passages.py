import unittest

from search_passages import retrieval_counts, retrieval_keys, search


class RetrievalNormalizationTest(unittest.TestCase):
    def test_matches_abbreviation_phrases_before_filtering_single_letters(self):
        examples = [
            ("net PP and E FY2018", "property, plant and equipment, net",
             "Property, plant and equipment, net | 385", "property, plant and equipment"),
            ("A R turnover", "accounts receivable", "Accounts receivable | 185", "r"),
        ]
        for query, expected, row, unexpected in examples:
            with self.subTest(query=query):
                keys = retrieval_keys(query)
                self.assertIn(expected, keys)
                self.assertNotIn(unexpected, keys)
                self.assertTrue({"a", "e", "r"}.isdisjoint(keys))
                self.assertEqual(search(query, [{"text": row}]), [{"text": row}])
        self.assertIn("accounts receivable", retrieval_keys("A/R"))
        self.assertEqual(search("cyclicality", [{"text": "Demand was cyclical."}]),
                         [{"text": "Demand was cyclical."}])

    def test_cost_of_sales_does_not_score_as_revenue(self):
        expense = {"text": "Cost of sales 15,357"}
        revenue = {"text": "Sales 38,655"}
        self.assertNotIn("revenue", retrieval_keys(expense["text"]))
        self.assertEqual(search("revenue", [expense]), [])
        self.assertEqual(search("revenue", [expense, revenue]), [revenue])
        self.assertEqual(search("COGS", [expense, revenue]), [expense])
        self.assertIn("gross margin percentage", retrieval_keys("Gross margin | 48.1 | %"))
        self.assertNotIn("gross profit", retrieval_keys("Gross margin | 48.1 | %"))
        self.assertIn("gross profit", retrieval_keys("Gross margin | 4,810"))
        variants = retrieval_counts("sales | net sales | revenue")
        self.assertEqual(sum(count for (group, _), count in variants.items() if group == "revenue"), 3)
        # Keep passage order for equal scores. Summing aliases would put the third row first.
        passages = [{"text": "revenue | revenue"}, {"text": "sales | sales"},
                    {"text": "revenue | sales"}]
        self.assertEqual(search("revenue", passages), passages)


if __name__ == "__main__":
    unittest.main()
