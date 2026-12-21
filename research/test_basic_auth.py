"""Verify startup validation and Basic Auth using synthetic credentials."""
import io
import os
import sys
import unittest
from base64 import b64encode
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

import run_web_evaluation as evaluation
import serve


class BasicAuthTests(unittest.TestCase):
    def test_public_server_requires_both_env_values(self):
        for present in ({}, {"BASIC_AUTH_USERNAME": "fixture-user"},
                        {"BASIC_AUTH_PASSWORD": "fixture-password"}):
            with self.subTest(present=tuple(present)), patch.dict(
                os.environ, {"PUBLIC_ORIGIN": "https://example.test", **present}, clear=True
            ), patch.object(sys, "argv", ["serve.py"]), patch.object(
                serve, "ThreadingHTTPServer"
            ) as server, redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as result:
                    serve.main()
                self.assertEqual(result.exception.code, 2)
                self.assertIn("BASIC_AUTH_USERNAME 和 BASIC_AUTH_PASSWORD", stderr.getvalue())
                server.assert_not_called()

    def test_public_server_passes_env_values_to_handler(self):
        env = {"PUBLIC_ORIGIN": "https://example.test", "SEC_USER_AGENT": "Fixture",
               "BASIC_AUTH_USERNAME": "fixture-user", "BASIC_AUTH_PASSWORD": "fixture-password"}
        with patch.dict(os.environ, env, clear=True), patch.object(
            sys, "argv", ["serve.py", "--report-html", "not-a-report.html"]
        ), patch.object(serve, "EdgarClient"), patch.object(serve, "ThreadingHTTPServer"), patch.object(
            serve, "handler_for"
        ) as factory, patch("builtins.print") as output:
            serve.main()
        self.assertEqual(factory.call_args.kwargs["basic_auth"], ("fixture-user", "fixture-password"))
        self.assertNotIn("fixture-password", str(output.call_args_list))

    def test_handler_challenges_missing_and_accepts_matching_credentials(self):
        factory = serve.handler_for(None, None, 8000, basic_auth=("fixture-user", "fixture-password"))
        handler = object.__new__(factory)
        handler.headers = {}
        handler.respond = Mock()
        self.assertFalse(handler.preview_authorized())
        self.assertEqual(handler.respond.call_args.args[0], 401)
        self.assertTrue(handler.respond.call_args.kwargs["challenge"])
        handler.headers = {"Authorization": "Basic " + b64encode(b"fixture-user:fixture-password").decode()}
        self.assertTrue(handler.preview_authorized())

    def test_remote_evaluator_checks_env_before_requests(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            sys, "argv", ["run_web_evaluation.py", "--origin", "https://example.test"]
        ), patch.object(evaluation, "urlopen") as opener, redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as result:
                evaluation.main()
        self.assertEqual(result.exception.code, 2)
        self.assertIn("BASIC_AUTH_USERNAME 和 BASIC_AUTH_PASSWORD", stderr.getvalue())
        opener.assert_not_called()

    def test_evaluation_only_sends_credentials_on_https_and_never_on_redirects(self):
        credentials = ("fixture-user", "fixture-password")
        with patch.object(evaluation, "urlopen") as opener:
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                evaluation.ask_page("question", origin="http://example.test", basic_auth=credentials)
            opener.assert_not_called()
            opener.return_value.__enter__.return_value.read.return_value = b'{"answer":"fixture"}'
            evaluation.ask_page("question", origin="https://example.test", basic_auth=credentials)
            request = opener.call_args.args[0]
            self.assertEqual(request.unredirected_hdrs["Authorization"],
                             "Basic " + b64encode(b"fixture-user:fixture-password").decode())
            self.assertNotIn("Authorization", request.headers)
            evaluation.ask_page("question")
            self.assertFalse(opener.call_args.args[0].has_header("Authorization"))
