"""Shared Paylink v2 client matching the tested Apisara Node.js request contract."""
import json
import logging
import os
from urllib.parse import urljoin

import requests

log = logging.getLogger("sarah.paylink")


class PaylinkError(RuntimeError):
    """Safe, user-displayable Paylink API error."""


def request(path, payload=None, method="POST"):
    """Call Paylink using the same v2 URL, headers, and JSON body as Apisara.

    PAYLINK_GATEWAY_URL is the variable used by the working Node.js demo.
    PAYLINK_API_BASE_URL remains supported for existing Python deployments.
    """
    base = (
        os.getenv("PAYLINK_GATEWAY_URL")
        or os.getenv("PAYLINK_API_BASE_URL")
        or "https://paylinkapibank.com"
    ).strip().rstrip("/")
    api_key = os.getenv("PAYLINK_API_KEY", "").strip()
    if not api_key:
        raise PaylinkError("Paylink API Key មិនទាន់បានកំណត់ទេ។")

    method = method.upper()
    url = base + "/" + path.lstrip("/")
    # Match the successful Node fetch request headers as closely as possible.
    headers = {
        "x-api-key": api_key,
        "Accept": "*/*",
        "User-Agent": "undici",
    }
    kwargs = {"headers": headers, "timeout": 25}
    if method == "GET":
        kwargs["params"] = payload or {}
    elif method == "POST":
        headers["Content-Type"] = "application/json"
        # Node's JSON.stringify emits compact JSON; use the same body format.
        kwargs["data"] = json.dumps(payload or {}, separators=(",", ":")).encode("utf-8")
    else:
        raise PaylinkError("Paylink request method មិនត្រឹមត្រូវ។")

    try:
        response = requests.request(method, url, **kwargs)
    except requests.RequestException as exc:
        log.warning("Paylink network failure method=%s path=%s type=%s", method, path, type(exc).__name__)
        raise PaylinkError("មិនអាចភ្ជាប់ Paylink បានទេ។ សូមពិនិត្យ Internet និង Gateway URL។") from None

    raw = response.text or ""
    try:
        result = response.json() if raw else {}
    except ValueError:
        result = {}

    if not response.ok:
        # Log provider's response body for diagnosis, but never log request headers/API key.
        log.warning(
            "Paylink rejected request status=%s method=%s path=%s response=%r",
            response.status_code, method, path, raw[:1200],
        )
        detail = ""
        if isinstance(result, dict):
            detail = str(result.get("error") or result.get("message") or result.get("detail") or "")
        if not detail and raw and not raw.lstrip().startswith(("<", "{")):
            detail = raw[:180].strip()
        suffix = (" — " + detail[:220]) if detail else ""
        raise PaylinkError(f"Paylink បានបដិសេធសំណើ (HTTP {response.status_code}){suffix}")

    if not isinstance(result, dict):
        log.warning("Paylink returned non-JSON response status=%s path=%s", response.status_code, path)
        raise PaylinkError("Paylink response មិនមែនជា JSON ត្រឹមត្រូវទេ។")
    return result
