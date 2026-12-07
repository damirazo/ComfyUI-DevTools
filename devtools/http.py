import os
import time

import httpx

from . import security as err
from .domain import Connection


class APIError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"HTTP {status}. Check endpoint, permissions, model and rate limits.")


def credential(name, base):
    if not name:
        return ""
    # Bind credentials to a server configured outside the workflow.
    if os.getenv("DEVTOOLS_URL_" + name, "").rstrip("/") != base:
        raise ValueError(f"Set DEVTOOLS_URL_{name} to the trusted API base URL")
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Missing environment variable {name}")
    return value


def rate_limit(response: httpx.Response) -> tuple[str, bool]:
    """Return a safe diagnostic and whether retrying can help. Never echo the API body."""
    try:
        data = response.json()
    except (ValueError, UnicodeError):
        data = {}
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        error = {}
    code, kind = error.get("code"), error.get("type")
    limits = {
        "credit_balance_exhausted": "Исчерпан баланс API.",
        "organization_spend_limit_exceeded": "Достигнут лимит расходов организации.",
        "project_spend_limit_exceeded": "Достигнут лимит расходов проекта.",
        "api_key_spend_limit_exceeded": "Достигнут лимит расходов API-ключа.",
        "organization_usage_limit_exceeded": "Исчерпана квота организации.",
        "billing_hard_limit_reached": "Достигнут лимит расходов API.",
        "insufficient_quota": "Недостаточно квоты API.",
    }
    for value in (code, kind):
        if isinstance(value, str) and value in limits:
            return (
                f"HTTP {response.status_code} · {value} — {limits[value]} Проверьте баланс и лимиты API.",
                False,
            )
    if code == "rate_limit_exceeded" or kind in ("rate_limit_error", "rate_limit_exceeded"):
        return (
            "HTTP 429 · rate_limit_exceeded — превышен лимит запросов или токенов. Повторите позже.",
            True,
        )
    return f"HTTP {response.status_code} — проверьте квоту API и частоту запросов.", True


def request(config: Connection, url, headers, *, params=None, body=None):
    for attempt in range(config.max_retries + 1):
        delay = 2**attempt
        try:
            with httpx.stream(
                "GET" if body is None else "POST",
                url,
                params=params,
                json=body,
                headers=headers,
                timeout=config.timeout,
                follow_redirects=False,
                trust_env=False,
            ) as stream:
                buffer = bytearray()
                for chunk in stream.iter_bytes(65536):
                    if len(buffer) + len(chunk) > 16 * 1024 * 1024:
                        raise err.InvalidResponse("HTTP response exceeds 16 MiB")
                    buffer.extend(chunk)
                r = httpx.Response(
                    stream.status_code,
                    headers={k: v for k, v in stream.headers.items() if k != "content-encoding"},
                    content=bytes(buffer),
                )
        except httpx.RequestError:
            if attempt == config.max_retries:
                raise err.NetworkTimeout("Network error or timeout") from None
        else:
            if r.is_success:
                return r
            if r.status_code == 401:
                raise err.AuthenticationError("Check API credentials")
            if r.status_code == 404:
                if body:
                    raise err.UnsupportedModel("Check model name and endpoint")
                if "/pulls/" in url or "/merge_requests/" in url:
                    raise err.RequestMissing("Check PR/MR number and permissions")
                raise err.RepositoryMissing("Check repository, path and permissions")
            limited = r.status_code == 403 and (
                r.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in r.headers
            )
            if r.status_code == 403 and not limited:
                raise err.PermissionDenied("Check API permissions")
            if limited or r.status_code == 429:
                diagnostic, retryable = rate_limit(r)
                if not retryable or attempt == config.max_retries:
                    raise err.RateLimit(diagnostic)
            if attempt == config.max_retries or (
                not limited and r.status_code not in (408, 429, 500, 502, 503, 504)
            ):
                raise APIError(r.status_code)
            retry = r.headers.get("retry-after", "")
            if retry.isdigit():
                delay = int(retry)
            elif limited:
                delay = int(r.headers.get("x-ratelimit-reset", "0")) - time.time()
            if delay > 30:
                raise err.RateLimit("Rate limit reached, retry later")
        time.sleep(max(0, delay))
