import os
import re
from pathlib import Path
from urllib.parse import urlsplit


class ReviewError(RuntimeError):
    pass


class AuthenticationError(ReviewError):
    pass


class PermissionDenied(ReviewError):
    pass


class RepositoryMissing(ReviewError):
    pass


class RequestMissing(ReviewError):
    pass


class RateLimit(ReviewError):
    pass


class NetworkTimeout(ReviewError):
    pass


class UnsupportedModel(ReviewError):
    pass


class InvalidResponse(ReviewError):
    pass


class InvalidSchema(InvalidResponse):
    pass


class BudgetExceeded(ReviewError):
    pass


class IncompleteDiff(ReviewError):
    pass


class AnalyzerMissing(ReviewError):
    pass


class ReportError(ReviewError):
    pass


def allowed(base: str, kind: str) -> None:
    defaults = {
        "git": ["https://api.github.com", "https://gitlab.com/api/v4"],
        "llm": [f"http://127.0.0.1:{p}/v1" for p in (1337, 8080, 1234, 8000)]
        + ["http://127.0.0.1:11434"],
    }
    endpoints = os.getenv("DEVTOOLS_" + kind.upper() + "_URLS", ",".join(defaults[kind])).split(",")
    if base not in [v.strip().rstrip("/") for v in endpoints]:
        raise PermissionDenied("Endpoint not in server allowlist")
    if (
        kind == "llm"
        and urlsplit(base).hostname not in ("127.0.0.1", "::1", "localhost")
        and os.getenv("DEVTOOLS_ALLOW_REMOTE_LLM") != "1"
    ):
        raise PermissionDenied("Remote LLM disabled on server")


def local_root(path: str) -> Path:
    roots = [Path(r).resolve() for r in os.getenv("DEVTOOLS_GIT_ROOTS", "").split(os.pathsep) if r]
    if path.startswith(("//", "\\\\")):
        raise PermissionDenied("Network paths are not allowed")
    if not roots:
        raise PermissionDenied("Set DEVTOOLS_GIT_ROOTS to trusted local directories")
    p = Path(path).resolve(strict=True)
    if not any(p.is_relative_to(r) for r in roots):
        raise PermissionDenied("Repository outside DEVTOOLS_GIT_ROOTS")
    return p


def sensitive(path: str) -> bool:
    return bool(
        re.search(
            r"(?i)(^|[/\\])(?:\.env|\.git(?:/|$)|\.ssh|\.aws|\.netrc|\.npmrc|\.pypirc|id_(rsa|dsa|ecdsa|ed25519)|[^/]*(?:credential|secret|password|token)|[^/]+\.(?:pem|key|pfx|p12|jks|kdbx)$)",
            path,
        )
    )


def redact(value: str) -> str:
    for name, v in os.environ.items():
        if v and (
            name.startswith("DEVTOOLS_URL_")
            or re.search("TOKEN|SECRET|PASSWORD|API_KEY", name, re.I)
        ):
            secret = os.getenv(name[13:]) if name.startswith("DEVTOOLS_URL_") else v
            if secret and len(secret) >= 4:
                value = value.replace(secret, "[redacted]")
    value = re.sub(
        r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
        "[private key]",
        value,
    )
    value = re.sub(
        r"(?i)(bearer\s+|(?:password|token|secret|api[_-]?key|authorization)[\x22']?\s*[:=]\s*[\x22']?)[^\s,\x22']+",
        r"\1[redacted]",
        value,
    )
    return re.sub(r"(?:gh[pousr]_|github_pat_|sk-|glpat-|AKIA)[\w-]{10,}", "[redacted]", value)
