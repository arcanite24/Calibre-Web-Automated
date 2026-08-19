#!/usr/bin/env python3
"""Isolated OpenRouter request worker with sanitized failure output.

The parent sends the request payload over stdin and enforces a hard subprocess
deadline. The API key is inherited through the environment, never stdin or argv.

Transient HTTP failures (429/5xx) are retried up to two extra attempts honoring
Retry-After; the final failure is reported as a JSON object on stdout so the
parent can classify per-status outcomes (rate limit, upstream error, ...).
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict

import requests


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
MAX_ATTEMPTS = 3
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


def _post_once(payload: Dict[str, Any], api_key: str, read_timeout: float) -> str:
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
    return response.json()["choices"][0]["message"]["content"]


def main() -> int:
    try:
        request_data: Dict[str, Any] = json.load(sys.stdin)
        payload = request_data["payload"]
        read_timeout = max(1.0, min(30.0, float(request_data.get("read_timeout_seconds", 12))))
        api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not api_key:
            return 2

        last_info: Dict[str, Any] = {"error": "unknown"}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                content = _post_once(payload, api_key, read_timeout)
                json.dump(content, sys.stdout, ensure_ascii=False)
                return 0
            except requests.RequestException as exc:
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None)
                info: Dict[str, Any] = {"error": type(exc).__name__, "status": status}
                if response is not None:
                    retry_after = response.headers.get("Retry-After")
                    if retry_after:
                        info["retry_after"] = retry_after
                    for header in ("x-ratelimit-remaining", "x-ratelimit-limit"):
                        value = response.headers.get(header)
                        if value:
                            info[header] = value
                last_info = info
                if status in RETRYABLE_STATUSES and attempt < MAX_ATTEMPTS:
                    delay = 0.0
                    if info.get("retry_after"):
                        try:
                            delay = float(info["retry_after"])
                        except (TypeError, ValueError):
                            delay = 0.0
                    time.sleep(min(max(delay, 1.0 * attempt), 10.0))
                    continue
                json.dump(last_info, sys.stdout)
                return 2

        json.dump(last_info, sys.stdout)
        return 2
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        sys.stderr.write(json.dumps({"error": type(exc).__name__, "status": status}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
