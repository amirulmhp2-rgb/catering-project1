import unittest

from services.ocr_service import _parse_gemini_text_parts


class OcrServiceTests(unittest.TestCase):
    def test_parses_json_split_across_markdown_fenced_parts(self):
        parsed = _parse_gemini_text_parts([
            {"text": "```json\n["},
            {"text": '\n  {"nama_toko": "REZKIE JAYA", "items": []}\n]'},
            {"text": "\n```"},
        ])

        self.assertEqual(parsed[0]["nama_toko"], "REZKIE JAYA")
        self.assertEqual(parsed[0]["items"], [])


if __name__ == "__main__":
    unittest.main()
