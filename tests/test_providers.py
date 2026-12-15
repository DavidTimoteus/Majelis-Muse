"""Provider parsing, URL validation, and HTTP adapter tests (mocked transport)."""

import unittest

import httpx

from app.providers import (
    GeminiClient,
    MuseClient,
    ProviderResult,
    assert_public_destination,
    extract_gemini_text,
    extract_openai_text,
    redact,
    validate_provider_url,
)


class ProviderParsingTests(unittest.TestCase):
    def test_extracts_openai_json_content(self):
        payload = {"choices": [{"message": {"content": "  Halo. "}}]}
        self.assertEqual(extract_openai_text(payload), "Halo.")

    def test_extracts_sse_delta_and_array_content(self):
        payload = (
            'data: {"choices":[{"delta":{"content":[{"type":"text","text":"Hai"}]}}]}\n'
            'data: {"choices":[{"delta":{"content":"!"}}]}\n'
            "data: [DONE]\n"
        )
        self.assertEqual(extract_openai_text(payload), "Hai!")

    def test_extracts_plain_text_without_sse_or_json(self):
        self.assertEqual(extract_openai_text("  plain provider reply  "), "plain provider reply")

    def test_extracts_gemini_candidate_parts(self):
        payload = {"candidates": [{"content": {"parts": [{"text": "  Second "}, {"text": " view "}]}}]}
        self.assertEqual(extract_gemini_text(payload), "Second  view")

    def test_empty_provider_payload_is_empty_text(self):
        self.assertEqual(extract_openai_text({"choices": []}), "")
        self.assertEqual(extract_gemini_text({"candidates": []}), "")


class ProviderUrlValidationTests(unittest.TestCase):
    def test_allows_loopback_http_gateway(self):
        self.assertEqual(
            validate_provider_url("http://127.0.0.1:18610/v1"),
            "http://127.0.0.1:18610/v1",
        )

    def test_rejects_non_loopback_http_gateway(self):
        with self.assertRaises(ValueError):
            validate_provider_url("http://example.com/v1")

    def test_rejects_credentials_in_gateway_url(self):
        with self.assertRaises(ValueError):
            validate_provider_url("https://user:pass@example.com/v1")

    def test_rejects_unsupported_schemes(self):
        with self.assertRaises(ValueError):
            validate_provider_url("file:///etc/passwd")

    def test_rejects_private_ip_literal_https(self):
        with self.assertRaises(ValueError):
            validate_provider_url("https://192.168.1.10/v1beta")

    def test_rejects_metadata_hostname(self):
        with self.assertRaises(ValueError):
            validate_provider_url("https://metadata.google.internal/v1")


class RedactionTests(unittest.TestCase):
    def test_redacts_known_secret_and_bearer_token(self):
        message = "Bearer SecretKey123 failed for key SecretKey123"
        cleaned = redact(message, ("SecretKey123",))
        self.assertNotIn("SecretKey123", cleaned)
        self.assertIn("[REDACTED]", cleaned)

    def test_truncates_long_error(self):
        result = redact("x" * 2000, ())
        self.assertLessEqual(len(result), 400)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_muse_chat_extracts_text(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertIn("Bearer", request.headers.get("authorization", ""))
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Jawaban nyata."}}]},
            )

        client = MuseClient(
            "http://127.0.0.1:18610/v1", "test-key", "model-a",
            transport=httpx.MockTransport(handler),
        )
        result = await client.chat([{"role": "user", "content": "Halo"}])
        self.assertTrue(result.ok)
        self.assertEqual(result.text, "Jawaban nyata.")

    async def test_muse_error_is_redacted_not_success(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text="invalid key test-key")

        client = MuseClient(
            "http://127.0.0.1:18610/v1", "test-key", "model-a",
            transport=httpx.MockTransport(handler),
        )
        result = await client.chat([{"role": "user", "content": "Halo"}])
        self.assertFalse(result.ok)
        self.assertNotIn("test-key", result.error)
        self.assertIn("401", result.error)

    async def test_gemini_chat_extracts_text(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertIn(":generateContent", request.url.path)
            self.assertEqual(request.headers.get("x-goog-api-key"), "gemini-key")
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Pendapat kedua."}]}}]})

        client = GeminiClient(
            "https://generativelanguage.googleapis.com/v1beta/models", "gemini-key", "gemini-2.0-flash",
            transport=httpx.MockTransport(handler),
        )
        result = await client.chat([{"role": "user", "content": "Halo"}])
        self.assertTrue(result.ok)
        self.assertEqual(result.text, "Pendapat kedua.")

    async def test_models_list_parsing(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"id": "model-a"}, {"id": "model-b"}]})

        client = MuseClient(
            "http://127.0.0.1:18610/v1", "test-key", "model-a",
            transport=httpx.MockTransport(handler),
        )
        result = await client.list_models()
        self.assertEqual(result.models, ("model-a", "model-b"))

    async def test_public_destination_rejects_private_dns(self):
        import unittest.mock as mock

        infos = [(2, 1, 6, "", ("10.0.0.5", 443))]
        with mock.patch("app.providers.socket.getaddrinfo", return_value=infos):
            with self.assertRaises(ValueError):
                await assert_public_destination("https://example.com/v1")


if __name__ == "__main__":
    unittest.main()
