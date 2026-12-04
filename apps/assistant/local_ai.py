"""Optional fixed-loopback Ollama adapter. Only aggregate CRM results are sent."""

import http.client
import json
import re

from django.conf import settings

MAX_RESPONSE_BYTES = 32 * 1024


class LocalModelUnavailable(ValueError):
    pass


def enabled():
    model = settings.CRM_OLLAMA_MODEL
    return bool(
        settings.CRM_OLLAMA_ENABLED
        and re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", model)
        and "cloud" not in model.casefold()
    )


def draft(question_key, count, displayed):
    if not enabled():
        raise LocalModelUnavailable
    prompt = {
        "report": question_key,
        "visible_record_count": count,
        "displayed_record_count": displayed,
    }
    payload = json.dumps(
        {
            "model": settings.CRM_OLLAMA_MODEL,
            "system": (
                "Write a brief internal CRM summary using only the supplied aggregate facts. "
                "Do not invent records, give financial advice, propose sending messages, or execute actions."
            ),
            "prompt": json.dumps(prompt),
            "stream": False,
            "options": {"num_predict": 256},
        }
    ).encode()
    connection = http.client.HTTPConnection("127.0.0.1", 11434, timeout=8)
    try:
        connection.request("POST", "/api/generate", body=payload, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise LocalModelUnavailable
        data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise LocalModelUnavailable
        parsed = json.loads(data)
        text = parsed.get("response") if isinstance(parsed, dict) and parsed.get("done") is True else None
        if not isinstance(text, str) or not text.strip():
            raise LocalModelUnavailable
        return text.strip()[:2000]
    except (OSError, http.client.HTTPException, ValueError):
        raise LocalModelUnavailable from None
    finally:
        connection.close()
