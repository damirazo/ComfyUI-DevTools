import json
from pathlib import Path
from time import monotonic
from typing import Protocol

from .domain import LLMConfig, Metrics, Response
from .http import APIError, credential, request
from .security import InvalidResponse, InvalidSchema, allowed, redact

PRESETS = {
    "openai": "https://api.openai.com/v1",
    "jan": "http://127.0.0.1:1337/v1",
    "llama.cpp": "http://127.0.0.1:8080/v1",
    "lm_studio": "http://127.0.0.1:1234/v1",
    "vllm": "http://127.0.0.1:8000/v1",
    "ollama": "http://127.0.0.1:11434",
    "openai_compatible": "http://127.0.0.1:8000/v1",
}


def strict_schema():
    # Strict OpenAI output requires every property, including nullable fields.
    schema = Response.model_json_schema()
    finding = schema["$defs"]["Finding"]
    finding["properties"]["confidence"].pop("default", None)
    finding["required"] = list(finding["properties"])
    return schema


class LLMProvider(Protocol):
    def models(self) -> list[str]: ...
    def review(self, system: str, prompt: str) -> tuple[Response, Metrics]: ...


class Fixture:
    def models(self):
        return ["demo"]

    def review(self, system: str, prompt: str) -> tuple[Response, Metrics]:
        data = (Path(__file__).parent / "demo/review.json").read_bytes()
        profile = system.splitlines()[0]
        sample = (
            json.loads(data).get(profile, {"findings": []})
            if prompt.startswith("Snapshot: broken\n") and "File orders/views.py (" in prompt
            else {"findings": []}
        )
        return Response.model_validate(sample), Metrics(
            model="DEMO · fixture", seconds=0, mode="fixture"
        )


class Chat:
    def __init__(self, c: LLMConfig):
        self.c = c
        self.base = c.base_url or PRESETS[c.provider]
        allowed(self.base, "llm")
        key = credential(c.api_key_env_var, self.base)
        self.headers = {"Authorization": "Bearer " + key} if key else {}

    def call(self, path, body=None):
        return request(self.c, self.base + path, self.headers, body=body).json()

    def models(self):
        return [m["id"] for m in self.call("/models")["data"]]

    def send(self, messages, mode):
        c = self.c
        body = {
            "model": c.model,
            "messages": messages,
            "temperature": c.temperature,
            "max_completion_tokens"
            if c.provider == "openai"
            else "max_tokens": c.max_output_tokens,
        }
        # Use the GPT-5 family's default sampling settings on the official API.
        if c.provider == "openai" and c.model.startswith("gpt-5"):
            del body["temperature"]
        elif c.seed >= 0:
            body["seed"] = c.seed
        if mode != "prompt_only":
            fmt = {"type": mode}
            if mode == "json_schema":
                fmt["json_schema"] = {
                    "name": "review",
                    "strict": True,
                    "schema": strict_schema(),
                }
            body["response_format"] = fmt
        data = self.call("/chat/completions", body)
        usage = data.get("usage") or {}
        return (
            data["choices"][0]["message"]["content"],
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
        )

    def review(self, system: str, prompt: str) -> tuple[Response, Metrics]:
        if not self.c.model.strip():
            raise InvalidResponse("Specify a model in LLM Provider Config")
        messages = [
            {"role": "system", "content": redact(system)},
            {"role": "user", "content": redact(prompt)},
        ]
        mode = self.c.structured_output_mode
        modes = ["json_schema", "json_object", "prompt_only"] if mode == "auto" else [mode]
        start = monotonic()
        for current in modes:
            try:
                raw, i, o = self.send(messages, current)
            except APIError as exc:
                if exc.status in (400, 415, 422) and current != modes[-1]:
                    continue
                raise
            try:
                response = Response.model_validate_json(raw)
            except ValueError:
                raise InvalidSchema("Expected JSON matching the review schema") from None
            return response, Metrics(
                model=self.c.model,
                seconds=monotonic() - start,
                mode=current,
                input_tokens=i,
                output_tokens=o,
            )
        raise RuntimeError("No supported response mode")


class Ollama(Chat):
    def models(self):
        return [m["name"] for m in self.call("/api/tags")["models"]]

    def send(self, messages, mode):
        c = self.c
        opts = {"temperature": c.temperature, "num_predict": c.max_output_tokens}
        if c.seed >= 0:
            opts["seed"] = c.seed
        body = {"model": c.model, "messages": messages, "stream": False, "options": opts}
        if mode != "prompt_only":
            body["format"] = Response.model_json_schema() if mode == "json_schema" else "json"
        data = self.call("/api/chat", body)
        return data["message"]["content"], data.get("prompt_eval_count"), data.get("eval_count")


def llm_provider(c: LLMConfig) -> LLMProvider:
    if c.provider == "fixture":
        return Fixture()
    return Ollama(c) if c.provider == "ollama" else Chat(c)
