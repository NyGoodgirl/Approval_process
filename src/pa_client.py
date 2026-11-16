"""Client that posts an Adaptive Card to Power Automate.

Uses urllib with bounded retries, backoff, and a host allowlist. JSON is encoded
with ensure_ascii so Thai text survives re-encoding, and URLs and tokens are
never logged.
"""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional
from urllib.parse import urlparse

_RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}
_ALLOWED_HOST_SUFFIXES = (".logic.azure.com", ".api.powerplatform.com")


def _build_ssl_context() -> Optional[ssl.SSLContext]:
    """Build an SSL context that trusts the OS trust store, if truststore is installed.

    Behind a corporate proxy that inspects SSL, the certificate is re-signed by a
    company root CA that lives in the OS store but not in certifi, so plain
    verification fails. truststore lets Python verify against the OS store
    without weakening the check. Returns None when truststore is absent so urllib
    falls back to its default on normal machines.
    """
    try:
        import truststore  # type: ignore
    except ImportError:
        return None
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


class PowerAutomateApprovalClient:
    def __init__(self, flow_url: str, timeout_seconds: int = 20, bearer_token: str = "") -> None:
        self._flow_url = flow_url
        self._timeout = timeout_seconds
        self._bearer = bearer_token.strip()
        self._ssl_context = _build_ssl_context()  # ใช้ OS trust store ถ้ามี truststore
        self._validate_url()

    def _validate_url(self) -> None:
        parsed = urlparse(self._flow_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host:
            raise ValueError("Power Automate trigger URL must use HTTPS.")
        if not any(host.endswith(s) for s in _ALLOWED_HOST_SUFFIXES):
            raise ValueError("Unexpected Power Automate host (not in allowlist).")

    def send(self, payload: Dict[str, Any], max_attempts: int = 3) -> int:
        # escape ไทยเป็น \uXXXX กันตัวอักษรเพี้ยนตอนผ่าน PA
        body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "team-approval-poc/1.0",
        }
        if self._bearer:
            headers["Authorization"] = f"Bearer {self._bearer}"

        for attempt in range(1, max_attempts + 1):
            req = urllib.request.Request(self._flow_url, data=body, method="POST", headers=headers)
            try:
                with urllib.request.urlopen(
                    req, timeout=self._timeout, context=self._ssl_context
                ) as resp:
                    if 200 <= resp.status < 300:
                        return resp.status
                    raise RuntimeError(f"Power Automate returned HTTP {resp.status}.")
            except urllib.error.HTTPError as err:
                if err.code not in _RETRYABLE_HTTP or attempt == max_attempts:
                    raise RuntimeError(f"Power Automate rejected request with HTTP {err.code}.") from None
            except urllib.error.URLError:
                if attempt == max_attempts:
                    raise RuntimeError("Power Automate could not be reached.") from None
            time.sleep(2 ** (attempt - 1))
        raise RuntimeError("Power Automate request failed after all attempts.")
