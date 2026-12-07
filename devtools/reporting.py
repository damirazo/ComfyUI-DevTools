import html
import json
import re
from collections import Counter
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel

from .domain import Report
from .git import file_links
from .security import ReportError, redact


def build_report(cs, requirements, findings, gate, context_stats, language, execution):
    if any(run.head and run.head != cs.head for run in findings.runs):
        raise ReportError("Findings from a different revision")
    results = findings.model_copy(deep=True)
    if not execution:
        for r in results.runs:
            r.seconds = 0
            r.metrics = []
    report = Report(
        provider=cs.git.provider,
        execution_included=execution,
        repository=(
            "DEMO/orders"
            if cs.git.provider == "fixture"
            else Path(cs.git.local_path).name
            if cs.git.provider == "local"
            else cs.git.repository
        ),
        number=cs.number,
        title=cs.title,
        description=cs.description,
        requirements=requirements.text if requirements else cs.description,
        base=cs.base,
        head=cs.head,
        files=[c.path for c in cs.changes],
        results=results,
        gate=gate,
        stats=json.loads(context_stats or "{}"),
        counts=dict(Counter(i.severity for i in results.findings)),
        categories=dict(Counter(i.category for i in results.findings)),
        language=language,
        links=file_links(cs, results),
    )
    report = Report.model_validate(clean(report.model_dump()))
    summary = f"{report.repository} #{cs.number} · {gate.status} · {len(results.findings)}"
    return report, render(report, "markdown"), report.model_dump_json(indent=2), summary


def clean(value):
    if isinstance(value, dict):
        return {
            redact(k): "[redacted]"
            if re.search(
                r"(?i)^(password|secret|api_key|token|authorization|local_path|private_key)$", k
            )
            else clean(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, str):
        return redact(value)
    return value


def inspect_data(value):
    if isinstance(value, BaseModel):
        value = value.model_dump()
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    value = clean(value)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    return text, len(text.encode())


def render(report: Report, fmt: str) -> str:
    if fmt == "json":
        return report.model_dump_json(indent=2)
    ru = report.language == "ru"

    def safe(s):
        return html.escape(re.sub(r"([\\*_`\[\]#|])", r"\\\1", str(s).replace("\n", " ")))

    def reference(i):
        loc = i.location
        if not loc:
            return "—"
        text = f"{safe(loc.file)}:{loc.start_line}–{loc.end_line} ({loc.side})"
        if i.id not in report.links:
            return text
        url = html.escape(report.links[i.id], quote=True)
        if fmt == "html":
            return f'<a href="{url}">{text}</a>'
        return f"[{text}]({url})"

    rows = [
        f"# {safe(report.repository)} #{report.number} · {safe(report.title)}",
        f"**{report.gate.status}** — {safe(report.gate.reason)}",
        f"{safe(report.base)} → {safe(report.head)}",
        safe(report.description),
        ("Требования" if ru else "Requirements") + " · " + safe(report.requirements),
        safe(report.counts) + " · " + safe(report.categories),
        "## " + ("Замечания" if ru else "Findings"),
    ]
    for i in report.results.findings:
        ref = reference(i)
        rows.append(
            f"- **{i.severity} · {safe(i.category)}** {ref} · {safe(i.title)} · {safe(i.sources)} · {i.validation_status}\n  {safe(i.description)} {safe(i.evidence)} → {safe(i.suggestion)}"
        )
    rows += ["## " + ("Покрытие" if ru else "Coverage"), safe(report.files), safe(report.stats)]
    rows.extend("- " + safe(w) for w in report.results.warnings)
    for r in report.results.runs:
        rows.append(f"- {safe(r.reviewer)} · {r.status} · {r.seconds:.2f}s · {len(r.ranges)} files")
        for met in r.metrics:
            usage = f"{met.input_tokens if met.input_tokens is not None else '?'}/{met.output_tokens if met.output_tokens is not None else '?'}"
            rows.append(f"  - {safe(met.model)} · {met.mode} · {met.seconds:.2f}s · tokens {usage}")
        rows.extend("  - " + safe(v) for v in r.errors + r.skipped)
    if fmt == "markdown":
        return "\n\n".join(rows)

    def block(row):
        tag = "h1" if row.startswith("# ") else "h2" if row.startswith("## ") else "p"
        text = row.lstrip("# ").replace("**", "").replace("\\_", "_")
        return f"<{tag}>{text}</{tag}>"

    return (
        '<!doctype html><meta charset="utf-8"><title>DevTools Review</title><style>body{max-width:80ch;margin:3em auto;font:18px/1.6 system-ui;overflow-wrap:anywhere}</style>'
        + "".join(block(row) for row in rows)
    )


def export(report: Report, prefix: str, fmt: str, root: str | Path) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", prefix):
        raise ReportError("Use letters, digits, - or _ for prefix")
    directory = Path(root).resolve() / "devtools"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise ReportError("Cannot create DevTools output directory") from None
    if directory.resolve() != directory:
        raise ReportError("Unsafe output directory")
    name = (
        prefix + "_" + uuid4().hex + "." + {"markdown": "md", "json": "json", "html": "html"}[fmt]
    )
    try:
        with (directory / name).open("x", encoding="utf8") as f:
            f.write(render(report, fmt))
    except OSError:
        raise ReportError("Check output directory permissions and disk space") from None
    return name
