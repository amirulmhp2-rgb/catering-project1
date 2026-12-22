import unittest

from services.telegram_message import send_telegram_message


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeClient:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def post(self, url, json):
        self.calls.append((url, json))
        return self.responses.pop(0)


class TelegramMessageTests(unittest.TestCase):
    def test_retries_rejected_html_as_plain_text(self):
        client = FakeClient([
            FakeResponse(400, {"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"}),
            FakeResponse(200, {"ok": True}),
        ])
        payload = {"text": "<b>Nota &amp; item &lt; 5</b>", "parse_mode": "HTML"}

        send_telegram_message(client, "https://telegram.test/send", payload)

        self.assertEqual(len(client.calls), 2)
        retry_payload = client.calls[1][1]
        self.assertNotIn("parse_mode", retry_payload)
        self.assertEqual(retry_payload["text"], "Nota & item < 5")

    def test_does_not_retry_successful_html(self):
        client = FakeClient([FakeResponse(200, {"ok": True})])

        send_telegram_message(client, "https://telegram.test/send", {"text": "<b>OK</b>", "parse_mode": "HTML"})

        self.assertEqual(len(client.calls), 1)


if __name__ == "__main__":
    unittest.main()
