import unittest
from unittest.mock import patch

from services.ocr_service import OCRService, _parse_gemini_text_parts, sanitize_ocr_log_text


class OcrServiceTests(unittest.TestCase):
    def test_parses_json_split_across_markdown_fenced_parts(self):
        parsed = _parse_gemini_text_parts([
            {"text": "```json\n["},
            {"text": '\n  {"nama_toko": "REZKIE JAYA", "items": []}\n]'},
            {"text": "\n```"},
        ])

        self.assertEqual(parsed[0]["nama_toko"], "REZKIE JAYA")
        self.assertEqual(parsed[0]["items"], [])

    def test_sanitize_ocr_log_text_redacts_api_keys_and_tokens(self):
        raw = (
            "Failed with x-goog-api-key: AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz123456 "
            "Authorization: Bearer super_secret_token_999 "
            "key=AIzaSyAnotherKeyValue1234567890 "
            "sb_secret_DUMMY_TEST_KEY_NOT_REAL"
        )
        sanitized = sanitize_ocr_log_text(raw)

        self.assertNotIn("AIzaSy", sanitized)
        self.assertNotIn("super_secret_token_999", sanitized)
        self.assertNotIn("sb_secret_", sanitized)
        self.assertIn("[REDACTED", sanitized)

    def test_extract_from_bytes_records_sanitized_error_when_json_invalid(self):
        class FakeResp:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {
                    "candidates": [
                        {"content": {"parts": [{"text": '{"incomplete": "AIzaSySecretKey123456789012345'}]}}
                    ]
                }

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def post(self, *args, **kwargs):
                return FakeResp()

        svc = OCRService()
        svc.api_key = "AIzaSyDummyKeyForTest123456789012345"
        with patch("services.ocr_service.httpx.Client", FakeClient):
            result = svc.extract_from_bytes(b"fake-image")

        self.assertIsNone(result)
        self.assertIsNotNone(svc.last_error_info)
        self.assertEqual(svc.last_error_info["stage"], "gemini_parse")
        self.assertNotIn("AIzaSy", svc.last_error_info["sanitized_excerpt"])


if __name__ == "__main__":
    unittest.main()
