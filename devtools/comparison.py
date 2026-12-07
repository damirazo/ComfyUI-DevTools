"""Sequential comparison. The reference rubric belongs only to the reviewed demo commit."""

import os
import re
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .domain import Context, Issue, LLMConfig, Model
from .llm import PRESETS
from .review import review, validate
from .security import redact

DEMO_HEAD = "3a886cb997cf7a90476b490ba4320822dafd1638"
# Match a verified reference AND a topical phrase. Never put these hints in the prompt.
RUBRIC = (
    ("Повтор запроса", 29, 38, r"идемпот|повторн|дубликат|idempoten|duplicate|unique|retry"),
    ("Атомарность", 29, 38, r"атомар|транзак|откат|частичн|atomic|transaction|rollback|partial"),
    ("Пустой заказ", 29, 38, r"пуст|empty|zero items|no items"),
    ("N+1", 41, 45, r"n\s*\+\s*1|на кажд|для кажд|per (?:order|row)|each order|query per"),
    ("Покрытие тестами", 1, 15, r"тест|test case|coverage|missing test|tests? for"),
)


class Result(Model):
    model: str
    provider: str
    status: str
    seconds: float
    schema_valid: bool | None
    output_tokens: int | None
    tokens_per_second: float | None
    gpu_peak_mib: int | None
    modes: list[str]
    errors: list[str]
    warnings: list[str]
    findings: list[Issue]
    matches: list[str] | None


class Comparison(Model):
    head: str
    preset: str
    reference: list[str]
    rows: list[Result]


def matches_reference(issues: list[Issue]) -> list[str]:
    matches = []
    for name, first, last, pattern in RUBRIC:
        path = "test_orders.py" if name == "Покрытие тестами" else "orders.py"
        for item in issues:
            loc = item.location
            if (
                loc
                and loc.file == path
                and loc.side == "new"
                and first <= loc.start_line <= last
                and re.search(pattern, item.title + " " + item.description, re.I)
            ):
                matches.append(name)
                break
    return matches


@contextmanager
def gpu_samples(enabled: bool):
    """Sample whole-device memory on GPU 0. Never infer model-only allocation."""
    samples = []
    exe = (
        Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/nvidia-smi.exe"
        if os.name == "nt"
        else Path("/usr/bin/nvidia-smi")
    )
    if not enabled or not exe.is_file():
        yield samples
        return
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            try:
                value = subprocess.run(
                    [
                        str(exe),
                        "--id=0",
                        "--query-gpu=memory.used",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    check=True,
                    timeout=2,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                samples.append(int(value.stdout.strip()))
            except (OSError, ValueError, subprocess.SubprocessError):
                return
            stop.wait(1)

    worker = threading.Thread(target=sample, daemon=True)
    worker.start()
    try:
        yield samples
    finally:
        stop.set()
        worker.join(timeout=2.5)


def compare(
    ctx: Context,
    a: LLMConfig,
    b: LLMConfig,
    preset: str,
    language: str,
    instructions: str,
    monitor_gpu: bool,
    refresh: int,
    c: LLMConfig | None = None,
) -> Comparison:
    reference = [item[0] for item in RUBRIC] if ctx.head == DEMO_HEAD else []
    result = Comparison(head=ctx.head, preset=preset, reference=reference, rows=[])
    for config in (a, b, c):
        if config is None:
            continue
        endpoint = config.base_url or PRESETS.get(config.provider, "")
        local = urlsplit(endpoint).hostname in {"127.0.0.1", "localhost", "::1"}
        with gpu_samples(monitor_gpu and local) as samples:
            findings, _, _ = review(
                ctx, config, preset, "", True, 30, language, instructions, refresh
            )
        run = findings.runs[0]
        verified, unknown, rejected, _ = validate(findings, ctx.diff, ctx.files, "strict")
        success = run.status == "success"
        metrics = run.metrics
        tokens = (
            sum(m.output_tokens for m in metrics if m.output_tokens is not None)
            if success and metrics and all(m.output_tokens is not None for m in metrics)
            else None
        )
        elapsed = sum(m.seconds for m in metrics)
        result.rows.append(
            Result(
                model=redact(config.model or config.provider),
                provider=config.provider,
                status=run.status,
                seconds=run.seconds,
                schema_valid=run.schema_valid,
                output_tokens=tokens,
                tokens_per_second=round(tokens / elapsed, 2)
                if tokens is not None and elapsed > 0
                else None,
                gpu_peak_mib=max(samples, default=None) if success else None,
                modes=[m.mode for m in metrics],
                errors=[redact(e) for e in run.errors],
                warnings=[redact(w) for w in findings.warnings],
                findings=verified.findings + unknown.findings + rejected.findings,
                matches=matches_reference(verified.findings)
                if reference and success and not findings.warnings
                else None,
            )
        )
    return result
