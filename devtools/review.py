import json
from pathlib import Path
from time import monotonic

from .domain import Context, Diff, Files, Findings, Gate, Issue, LLMConfig, Run
from .llm import llm_provider, strict_schema
from .security import InvalidSchema, ReviewError, redact
from .services import chunks, matches, tokens

LEVELS = ["info", "minor", "major", "critical"]
PROMPTS = Path(__file__).parent / "prompts"
PROFILES = ["quality", "requirements", "architecture", "orm", "tests", "security", "custom"]


def review(
    ctx: Context,
    llm: LLMConfig,
    preset: str,
    custom: str,
    enabled: bool,
    max_findings: int,
    language: str,
    instructions: str,
    refresh: int,
) -> tuple[Findings, str, str]:
    run = Run(head=ctx.head, source="llm", reviewer=preset, skipped=ctx.diff.skipped.copy())
    out = Findings(runs=[run], warnings=ctx.warnings.copy())
    if not enabled:
        run.status = "disabled"
    elif llm.provider == "fixture" and not ctx.demo:
        run.status = "incomplete"
        run.errors.append("Fixture LLM requires the demo project. Select a real model.")
    elif preset == "requirements" and not ctx.requirements.strip():
        run.status = "incomplete"
        run.errors.append("Missing requirements")
    elif preset == "custom" and not custom.strip():
        run.status = "incomplete"
        run.errors.append("Missing custom prompt")
    else:
        start = monotonic()
        try:
            provider = llm_provider(llm)
            criteria = (
                custom
                if preset == "custom"
                else (PROMPTS / (preset + ".txt")).read_text(encoding="utf8")
            )
            schema = strict_schema()
            system = "\n".join(
                [
                    preset,
                    criteria,
                    instructions,
                    "Language " + language,
                    (PROMPTS / "common.txt").read_text(encoding="utf8"),
                    json.dumps(schema),
                ]
            )
            parts, warnings = chunks(
                ctx, min(ctx.stats["budget"], llm.context_budget - len(system))
            )
            out.warnings = list(dict.fromkeys(out.warnings + warnings))
            for part in parts:
                response, metrics = provider.review(system, part.text)
                run.metrics.append(metrics)
                run.context_files = list(dict.fromkeys(run.context_files + part.files))
                for path, old_path, row in part.rows:
                    if row.new:
                        run.ranges.setdefault(path, []).append(row.new)
                    if row.old:
                        run.old_ranges.setdefault(old_path, []).append(row.old)
                for item in response.findings:
                    data = item.model_dump()
                    for k, v in data.items():
                        if isinstance(v, str):
                            data[k] = redact(v)
                    if data["location"]:
                        data["location"]["file"] = redact(data["location"]["file"])
                    out.findings.append(Issue(**data, source="llm", reviewer=preset))
            if run.metrics:
                run.schema_valid = True
            out = merge(out)
            if len(out.findings) > max_findings:
                out.warnings.append("Finding limit reached")
                out.findings = out.findings[:max_findings]
        except (
            ReviewError,
            ValueError,
            RuntimeError,
            OSError,
            KeyError,
            TypeError,
            IndexError,
        ) as e:
            run.status = "error"
            if isinstance(e, InvalidSchema):
                run.schema_valid = False
            run.errors.append(
                str(e)
                if isinstance(e, ReviewError)
                else type(e).__name__ + " — check model, settings and response format"
            )
        run.seconds = monotonic() - start if llm.provider != "fixture" else 0
    summary = f"{preset} · {run.status} · {len(out.findings)} · {run.seconds:.2f}s"
    if run.metrics:
        summary += " · " + run.metrics[0].model
    return out, summary, run.model_dump_json()


def merge(*groups: Findings) -> Findings:
    out = Findings()
    seen = {}
    if len({run.head for group in groups for run in group.runs if run.head}) > 1:
        raise ValueError("Review revisions differ")
    for group in groups:
        out.runs.extend(group.runs)
        out.warnings.extend(group.warnings)
        for item in group.findings:
            prior = seen.get(item.id)
            if prior is None:
                seen[item.id] = item.model_copy(deep=True)
            else:
                prior.sources = list(dict.fromkeys(prior.sources + item.sources))
                if LEVELS.index(item.severity) > LEVELS.index(prior.severity):
                    prior.severity = item.severity
    out.findings = sorted(seen.values(), key=lambda i: (-LEVELS.index(i.severity), i.id))
    out.warnings = list(dict.fromkeys(out.warnings))
    return out


def verify(item: Issue, diff: Diff, files: Files, mode: str) -> str:
    loc = item.location
    if not loc:
        return "unverified"
    if loc.end_line < loc.start_line:
        return "rejected"
    change = next(
        (
            c
            for c in diff.changes
            if (c.path if loc.side == "new" else c.old_path or c.path) == loc.file
        ),
        None,
    )
    if not change and loc.file not in files.contents:
        return "rejected" if not diff.warnings else "unverified"
    if change and (
        (loc.side == "old" and change.status == "added")
        or (loc.side == "new" and change.status == "removed")
    ):
        return "rejected"
    if loc.side == "new" and loc.file in files.contents:
        lines = files.contents[loc.file].splitlines()
        if loc.end_line > len(lines):
            return "rejected"
        snippet = lines[loc.start_line - 1 : loc.end_line]
    else:
        snippet = [
            r.text
            for r in diff.rows.get(change.path if change else loc.file, [])
            if loc.start_line <= (getattr(r, loc.side) or 0) <= loc.end_line
        ]
        if len(snippet) != loc.end_line - loc.start_line + 1:
            return "unverified"
    if item.evidence and item.evidence not in "\n".join(snippet):
        return "rejected"
    if mode == "strict" and not item.evidence:
        return "unverified"
    return "verified"


def validate(
    findings: Findings, diff: Diff, files: Files, mode: str
) -> tuple[Findings, Findings, Findings, str]:
    if files.head != diff.head or any(run.head and run.head != diff.head for run in findings.runs):
        raise ValueError("Files and diff revisions differ")
    groups = {
        k: Findings(
            runs=findings.runs,
            warnings=list(dict.fromkeys(findings.warnings + diff.warnings + files.warnings)),
        )
        for k in ("verified", "unverified", "rejected")
    }
    for i in findings.findings:
        status = verify(i, diff, files, mode)
        if status == "verified" and i.location and i.source == "llm":
            loc = i.location
            runs = [run for run in findings.runs if run.source + "/" + run.reviewer in i.sources]

            def covered(run, loc):
                if loc.side == "new" and loc.file in run.context_files:
                    return True
                lines = (run.ranges if loc.side == "new" else run.old_ranges).get(loc.file, [])
                return loc.start_line in lines and loc.end_line in lines

            if runs and not any(covered(run, loc) for run in runs):
                status = "unverified"
        groups[status].findings.append(i.model_copy(update={"validation_status": status}))
    counts = {k: len(v.findings) for k, v in groups.items()}
    if counts["unverified"] or counts["rejected"]:
        groups["verified"].warnings.append("Unconfirmed locations: " + json.dumps(counts))
    return *groups.values(), json.dumps(counts)


def filter_items(findings, minimum, categories, sources, status, include, exclude):
    groups = [Findings(runs=findings.runs, warnings=findings.warnings) for _ in range(2)]
    for i in findings.findings:
        ok = (
            LEVELS.index(i.severity) >= LEVELS.index(minimum)
            and (not categories or i.category in tokens(categories))
            and (
                not sources
                or any(s in tokens(sources) for pair in i.sources for s in pair.split("/") + [pair])
            )
            and (status == "all" or status == i.validation_status)
            and matches(i.location.file if i.location else "", include, exclude)
        )
        groups[0 if ok else 1].findings.append(i)
    return tuple(groups)


def gate(
    findings,
    max_critical,
    max_major,
    max_minor,
    require_static,
    require_requirements,
    fail_incomplete,
    block_llm,
):
    limits = {"critical": max_critical, "major": max_major, "minor": max_minor}
    runs = findings.runs
    static = [r for r in runs if r.source == "static_analysis"]
    req = [r for r in runs if r.reviewer == "requirements"]
    required = (static if require_static else []) + (req if require_requirements else [])

    def answer(status, reason):
        g = Gate(passed=status == "PASSED", status=status, reason=reason)
        return g, g.passed, g.status, g.reason

    if any(r.status in ("error", "unavailable") for r in required):
        return answer("ERROR", "Required analyzer failed or unavailable")
    if (
        (require_static and not static)
        or (require_requirements and not req)
        or any(r.status != "success" for r in required)
        or not any(r.status == "success" for r in runs)
    ):
        return answer("INCOMPLETE", "Required review missing or disabled")
    if any(r.status not in ("success", "disabled") for r in runs) or (
        fail_incomplete and findings.warnings
    ):
        return answer("INCOMPLETE", "Review errors or incomplete context")
    counts = dict.fromkeys(limits, 0)
    human = False
    for i in findings.findings:
        if i.validation_status == "rejected":
            continue
        ai = all(s.startswith("llm/") for s in i.sources)
        if i.validation_status != "verified" or (ai and not block_llm):
            human = True
        elif i.severity in counts:
            counts[i.severity] += 1
    if any(counts[k] > limit for k, limit in limits.items()):
        return answer("CHANGES_REQUESTED", json.dumps(counts))
    if human:
        return answer("NEEDS_HUMAN_REVIEW", "Check LLM conclusions and unverified references")
    return answer("PASSED", "Thresholds satisfied")
