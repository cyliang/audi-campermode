"""Offline wire-contract tests for explicit compatibility headers and encoding."""

import gzip
import io
import json
import unittest
from unittest.mock import Mock
import zlib

from audi_campermode.market import AUTH0_TOKEN_URL, MARKETS_URL, ConnectionFailure, HEADERS, JsonTransport


class Response(io.BytesIO):
    def __init__(self, raw, *, code=200, encoding="identity"):
        super().__init__(raw)
        self.code = code
        self.headers = {"Content-Encoding": encoding}


class TransportTests(unittest.TestCase):
    def transport(self, response, **kwargs):
        transport = JsonTransport(**kwargs)
        transport.opener = Mock()
        transport.opener.open.return_value = response
        return transport

    def test_explicit_headers_replace_defaults_without_global_mutation(self):
        original = dict(HEADERS)
        transport = self.transport(Response(b"{}"), default_headers={
            "User-Agent": "documented-test-client", "Accept-Language": "zh-TW, zh; q=0.9",
        })
        transport.request("POST", AUTH0_TOKEN_URL,
                          form={"client_id": "public-test-client", "scope": "openid profile"})
        request = transport.opener.open.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "documented-test-client")
        self.assertEqual(request.get_header("Accept-language"), "zh-TW, zh; q=0.9")
        self.assertEqual(request.get_header("Content-type"), "application/x-www-form-urlencoded")
        self.assertIsNone(request.get_header("X-app-version"))
        self.assertEqual(request.data, b"client_id=public-test-client&scope=openid%20profile")
        self.assertEqual(HEADERS, original)
        self.assertEqual(transport.opener.open.call_count, 1)

    def test_gzip_and_deflate_preserve_oauth_error_for_diagnosis(self):
        body = {"error": "unauthorized_client", "error_description": "synthetic reason"}
        raw = json.dumps(body).encode()
        for encoding, encoded in (("gzip", gzip.compress(raw)), ("deflate", zlib.compress(raw))):
            with self.subTest(encoding=encoding):
                transport = self.transport(Response(encoded, code=403, encoding=encoding))
                self.assertEqual(transport.request("POST", AUTH0_TOKEN_URL, form={}), (403, body))
                self.assertEqual(transport.opener.open.call_count, 1)

    def test_compression_expansion_is_bounded(self):
        transport = self.transport(Response(gzip.compress(b"x" * 2_000_001), encoding="gzip"))
        with self.assertRaises(ConnectionFailure) as error:
            transport.request("GET", MARKETS_URL)
        self.assertEqual(error.exception.code, "response_too_large")

    def test_malformed_compression_does_not_expose_response(self):
        for raw in (b"private-response-text", gzip.compress(b"{}")[0:-4]):
            transport = self.transport(Response(raw, encoding="gzip"))
            with self.assertRaises(ConnectionFailure) as error:
                transport.request("GET", MARKETS_URL)
            self.assertEqual(error.exception.code, "invalid_compressed_response")
            self.assertNotIn("private-response", str(error.exception))

    def test_unknown_encoding_is_not_misreported_as_empty_oauth_response(self):
        transport = self.transport(Response(b"{}", encoding="unknown"))
        with self.assertRaises(ConnectionFailure) as error:
            transport.request("GET", MARKETS_URL)
        self.assertEqual(error.exception.code, "unsupported_content_encoding")

    def test_compressed_trailing_bytes_or_members_are_not_silently_discarded(self):
        for raw in (gzip.compress(b"{}") + b"trailing", gzip.compress(b"{}") + gzip.compress(b"another member")):
            transport = self.transport(Response(raw, encoding="gzip"))
            with self.assertRaises(ConnectionFailure) as error:
                transport.request("GET", MARKETS_URL)
            self.assertEqual(error.exception.code, "invalid_compressed_response")


if __name__ == "__main__":
    unittest.main()
