"""Launch comfy with a process-local OpenAI configuration for the live demo."""

import argparse
import getpass
import os
import shutil
import subprocess
import sys
import warnings

import httpx

BASE = "https://api.openai.com/v1"
MODEL = "gpt-5.4-mini"
KEY = "DEVTOOLS_OPENAI_API_KEY"


def configure(key: str) -> dict[str, str]:
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise SystemExit("Invalid OpenAI API key format.")
    env = os.environ.copy()
    env[KEY] = key
    env["DEVTOOLS_URL_" + KEY] = BASE
    env["DEVTOOLS_LLM_URLS"] = BASE
    env["DEVTOOLS_GIT_URLS"] = "https://api.github.com"
    env["DEVTOOLS_ALLOW_REMOTE_LLM"] = "1"
    return env


def check(key: str) -> None:
    try:
        response = httpx.get(
            f"{BASE}/models/{MODEL}",
            headers={"Authorization": "Bearer " + key},
            timeout=15,
            follow_redirects=False,
            trust_env=False,
        )
    except httpx.RequestError:
        raise SystemExit("Cannot reach OpenAI. Check network and TLS settings.") from None
    if response.status_code != 200:
        raise SystemExit(f"OpenAI HTTP {response.status_code}. Check API key and model access.")
    print(f"OpenAI model accessible: {MODEL}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Check model access without launching ComfyUI"
    )
    args = parser.parse_args()
    key = os.getenv(KEY) or os.getenv("OPENAI_API_KEY")
    if not key:
        if not sys.stdin.isatty():
            raise SystemExit("Run from a terminal or set " + KEY)
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("OpenAI API key (hidden, session only): ")
    env = configure(key.strip())
    check(env[KEY])
    if args.check:
        return 0
    comfy = shutil.which("comfy")
    if not comfy:
        raise SystemExit("comfy CLI not found. Activate your ComfyUI environment.")
    print("OpenAI enabled for this ComfyUI process. Only run trusted workflows.")
    return subprocess.call([comfy, "launch"], env=env)


if __name__ == "__main__":
    sys.exit(main())
