#!/usr/bin/env python3
"""Isolated OpenRouter request worker with sanitized failure output.

The parent sends the request payload over stdin and enforces a hard subprocess
deadline. The API key is inherited through the environment, never stdin or argv.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict

import requests


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


def main() -> int:
    try:
        request_data: Dict[str, Any] = json.load(sys.stdin)
        payload = request_data["payload"]
        read_timeout = max(1.0, min(30.0, float(request_data.get("read_timeout_seconds", 12))))
        api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not api_key:
            return 2
        response = requests.post(
            ENDPOINT,
            headers={
                "Authorization": "Bearer " + api_key,
                "Content-Type": "application/json",
                "HTTP-Referer": "https://books.multivac.club/",
                "X-Title": "Calibre-Web Automated metadata inference",
            },
            json=payload,
            timeout=(3.05, read_timeout),
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        json.dump(content, sys.stdout, ensure_ascii=False)
        return 0
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        sys.stderr.write(json.dumps({"error": type(exc).__name__, "status": status}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
