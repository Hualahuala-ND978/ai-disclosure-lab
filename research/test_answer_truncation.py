"""Check the single retry policy against model responses recorded as incomplete."""
import unittest
from unittest.mock import patch

from first_ai_call import answer_was_truncated, make_payload, request_answer


def reply(text, reason=None):
    return {
        "status": "incomplete" if reason else "completed",
        "incomplete_details": {"reason": reason} if reason else None,
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
    }


class AnswerTruncationTest(unittest.TestCase):
    def test_only_retry_length_and_only_change_cap(self):
        first = reply("partial", "max_output_tokens")
        for second in (reply("full"), reply("longer partial", "max_output_tokens")):
            with self.subTest(second=second), patch("first_ai_call.send_payload", side_effect=[first, second]) as send:
                self.assertEqual(request_answer("question", "evidence", "unused", web=True), second)
                original = make_payload("question", "evidence", web=True)
                self.assertEqual(send.call_args_list[0].args[0], original)
                self.assertEqual(send.call_args_list[1].args[0], {**original, "max_output_tokens": 800})

    def test_preserve_first_response_on_retry_failure(self):
        first = reply("partial", "max_output_tokens")
        for failure in (TimeoutError(), reply("", "max_output_tokens")):
            with self.subTest(failure=failure), patch("first_ai_call.send_payload", side_effect=[first, failure]):
                self.assertTrue(answer_was_truncated(request_answer("question", "evidence", "unused")))

    def test_other_incomplete_reason_does_not_retry(self):
        with patch("first_ai_call.send_payload", return_value=reply("", "content_filter")) as send:
            request_answer("question", "evidence", "unused")
            send.assert_called_once()
