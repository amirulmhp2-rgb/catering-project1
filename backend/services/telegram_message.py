import html
import re
from typing import Any, Dict


TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|a|blockquote|tg-spoiler)(?:\s+[^>]*)?\s*>",
    re.IGNORECASE,
)


def send_telegram_message(client, url: str, payload: Dict[str, Any]) -> None:
    response = client.post(url, json=payload)
    try:
        result = response.json()
    except ValueError:
        result = {}

    description = str(result.get("description") or "")
    error_code = result.get("error_code", response.status_code)
    rejected_entity = (
        int(error_code or 0) == 400
        and any(word in description.lower() for word in ("entity", "parse", "tag"))
    )

    if payload.get("parse_mode") == "HTML" and rejected_entity:
        plain_payload = dict(payload)
        plain_payload.pop("parse_mode", None)
        plain_payload["text"] = html.unescape(TAG_RE.sub("", str(payload.get("text", ""))))
        plain_response = client.post(url, json=plain_payload)
        plain_response.raise_for_status()
        try:
            plain_result = plain_response.json()
        except ValueError:
            plain_result = {}
        if plain_result.get("ok") is False:
            raise RuntimeError(str(plain_result.get("description") or "Telegram menolak pesan"))
        return

    response.raise_for_status()
    if result.get("ok") is False:
        raise RuntimeError(description or "Telegram menolak pesan")