from hashlib import sha256
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, str_strip_whitespace=False)


class Connection(Model):
    base_url: str = ""
    timeout: float = Field(default=30, gt=0, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, v):
        if v:
            u = httpx.URL(v)
            if (
                u.scheme not in ("http", "https")
                or not u.host
                or u.userinfo
                or u.query
                or u.fragment
            ):
                raise ValueError("Expected HTTP(S) base URL without credentials, query or fragment")
        return v.rstrip("/")


EnvName = Field(default="", pattern=r"^(?:[A-Za-z_][A-Za-z_0-9]*)?$")


class GitConfig(Connection):
    provider: Literal["github", "gitlab", "local", "fixture"] = "fixture"
    repository: str = ""
    token_env_var: str = EnvName
    local_path: str = ""
    refresh: int = 0


class LLMConfig(Connection):
    provider: Literal[
        "fixture", "openai_compatible", "openai", "jan", "llama.cpp", "lm_studio", "vllm", "ollama"
    ] = "fixture"
    model: str = ""
    api_key_env_var: str = EnvName
    temperature: float = Field(default=0, ge=0, le=2)
    max_output_tokens: int = Field(default=2048, ge=1)
    context_budget: int = Field(default=16000, ge=512)
    structured_output_mode: Literal["auto", "json_schema", "json_object", "prompt_only"] = "auto"
    seed: int = Field(default=-1, ge=-1)


class Change(Model):
    path: str
    old_path: str = ""
    status: str = "modified"
    patch: str = ""
    incomplete: bool = False
    binary: bool = False


class Changeset(Model):
    number: int = 0
    git: GitConfig
    title: str
    description: str = ""
    base: str
    head: str
    source: str = ""
    target: str = ""
    head_repo: str = ""
    changes: list[Change]
    warnings: list[str] = []


class Row(Model):
    old: int | None
    new: int | None
    text: str


class Diff(Model):
    head: str = ""
    rows: dict[str, list[Row]] = {}
    skipped: list[str] = []
    changes: list[Change]
    added: dict[str, list[int]]
    warnings: list[str] = []


class Files(Model):
    head: str = ""
    contents: dict[str, str] = {}
    warnings: list[str] = []


class Requirements(Model):
    text: str


class Rules(Model):
    warnings: list[str] = []
    text: str


class Context(Model):
    demo: bool = False
    chunks: list[str] = []
    warnings: list[str] = []
    stats: dict = {}
    head: str = ""
    title: str
    description: str
    diff: Diff
    files: Files
    requirements: str = ""
    rules: str = ""


Severity = Literal["info", "minor", "major", "critical"]
Source = Literal["llm", "static_analysis", "deterministic_rule"]


class Location(Model):
    file: str = Field(min_length=1)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    side: Literal["old", "new"]


class Finding(Model):
    severity: Severity
    category: str = Field(pattern="^[a-z][a-z0-9_-]{0,63}$")
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    location: Location | None
    evidence: str
    suggestion: str
    confidence: float | None = Field(None, ge=0, le=1)


class Response(Model):
    findings: list[Finding]


class Issue(Finding):
    schema_version: Literal[1] = 1
    id: str = ""
    source: Source
    reviewer: str
    sources: list[str] = []
    validation_status: Literal["unverified", "verified", "rejected"] = "unverified"

    @model_validator(mode="after")
    def identity(self):
        key = (
            self.location,
            self.category,
            self.title,
            self.description,
            self.evidence,
            self.suggestion,
        )
        self.id = sha256(repr(key).encode()).hexdigest()[:20]
        if not self.sources:
            self.sources = [self.source + "/" + self.reviewer]
        return self


class Metrics(Model):
    model: str
    seconds: float
    mode: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class Run(Model):
    head: str = ""
    context_files: list[str] = []
    reviewer: str
    source: Source
    status: Literal["success", "disabled", "unavailable", "error", "incomplete"] = "success"
    seconds: float = 0
    ranges: dict[str, list[int]] = {}
    old_ranges: dict[str, list[int]] = {}
    skipped: list[str] = []
    errors: list[str] = []
    metrics: list[Metrics] = []
    schema_valid: bool | None = None


class Findings(Model):
    findings: list[Issue] = []
    runs: list[Run] = []
    warnings: list[str] = []


class Gate(Model):
    passed: bool
    status: Literal["PASSED", "CHANGES_REQUESTED", "NEEDS_HUMAN_REVIEW", "INCOMPLETE", "ERROR"]
    reason: str


class Report(Model):
    provider: str = ""
    execution_included: bool = True
    repository: str
    number: int
    title: str
    description: str
    requirements: str
    base: str
    head: str
    files: list[str]
    results: Findings
    gate: Gate
    stats: dict
    counts: dict
    categories: dict
    language: str
    links: dict[str, str] = {}
