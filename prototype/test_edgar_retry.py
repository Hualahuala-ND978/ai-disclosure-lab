"""Verify transient SEC responses without making network requests."""
import errno
import unittest
from email.message import Message
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from edgar import EdgarClient, EdgarResponseError

URL = "https://data.sec.gov/submissions/CIK0000789570.json"


class EdgarRetryTest(unittest.TestCase):
    def setUp(self):
        self.client = EdgarClient("Example Contact example@example.org")

    def test_transient_retry_logs_and_recovers(self):
        headers = Message()
        headers["Retry-After"] = "3"
        failures = [HTTPError(URL, 502, "Bad Gateway", headers, None), URLError(TimeoutError())]
        with patch.object(self.client, "fetch_once", side_effect=[*failures, b"{}"]) as fetch:
            with patch("edgar.sleep") as sleep, self.assertLogs("edgar", level="INFO") as logs:
                self.assertEqual(self.client.fetch(URL, "application/json", 1000), b"{}")
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [3, 2])
        self.assertEqual(fetch.call_count, 3)
        self.assertIn("http_status=502 retries=0", logs.output[0])
        self.assertIn("TimeoutError", logs.output[1])
        self.assertIn("recovered", logs.output[2])
        for call in fetch.call_args_list:
            self.assertEqual(call.args[0].get_header("User-agent"), "Example Contact example@example.org")

    def test_at_most_three_retries(self):
        error = URLError(ConnectionResetError(errno.ECONNRESET, "reset"))
        with patch.object(self.client, "fetch_once", side_effect=error) as fetch:
            with patch("edgar.sleep") as sleep, self.assertLogs("edgar"):
                with self.assertRaises(URLError):
                    self.client.fetch(URL, "application/json", 1000)
        self.assertEqual(fetch.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2, 4])

    def test_permanent_errors_are_not_retried(self):
        for error in (HTTPError(URL, 403, "Forbidden", None, None), EdgarResponseError("Unexpected format")):
            with self.subTest(error=error), patch.object(self.client, "fetch_once", side_effect=error) as fetch:
                with self.assertLogs("edgar"), self.assertRaises(type(error)):
                    self.client.fetch(URL, "application/json", 1000)
                fetch.assert_called_once()
