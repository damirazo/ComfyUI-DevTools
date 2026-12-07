import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from time import monotonic
from typing import Protocol

from .domain import Diff, Files, Findings, Issue, Location, Run
from .security import AnalyzerMissing, redact


class Analyzer(Protocol):
    def __call__(
        self, path: str, source: str, configuration: str
    ) -> list[tuple[int, str, str]]: ...


def invoke(cmd, source):
    proc = subprocess.run(
        cmd,
        input=source.encode(),
        check=False,
        capture_output=True,
        timeout=15,
        cwd=Path(__file__).parent,
        env={
            k: v
            for k, v in os.environ.items()
            if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
        },
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError("Analyzer failed")
    return json.loads(proc.stdout)


SQL_RULES = {
    "sql_commit_in_loop": (
        "Частичная запись при сбое в цикле",
        "reliability",
        "Если операция должна быть атомарной, объедините все записи в одну транзакцию с откатом при ошибке.",
    ),
    "sql_select_in_loop": (
        "Возможный N+1 при чтении связанных записей",
        "performance",
        "Загрузите связанные строки одним запросом и сгруппируйте их по ключу либо используйте JOIN.",
    ),
}


def python_ast(path, source, configuration):
    if configuration and set(configuration.split(",")) - {
        *SQL_RULES,
        "bare_except",
        "mutable_default",
        "syntax",
    }:
        raise ValueError("Unknown AST check")
    rows = invoke(
        [sys.executable, "-I", "-B", str(Path(__file__).with_name("ast_worker.py").resolve())],
        source,
    )
    return [row for row in rows if not configuration or row[1] in configuration.split(",")]


def ruff(path, source, configuration):
    exe = shutil.which("ruff")
    if not exe:
        raise AnalyzerMissing("Install Ruff in the ComfyUI environment")
    args = [
        exe,
        "check",
        "--isolated",
        "--no-cache",
        "--output-format=json",
        "--stdin-filename=source" + Path(path).suffix,
    ]
    if configuration:
        if not re.fullmatch("[A-Z0-9,]+", configuration):
            raise ValueError("Expected Ruff selectors")
        args.append("--select=" + configuration)
    return [
        (f["location"]["row"], f["code"] or "syntax", f["message"])
        for f in invoke(args + ["-"], source)
    ]


def analyze(
    files: Files, diff: Diff, analyzer: str, configuration: str, enabled: bool, changed_only: bool
) -> tuple[Findings, str, str]:
    if files.head and files.head != diff.head:
        raise ValueError("Files and diff revisions differ")
    tool: Analyzer = {"ruff": ruff, "python_ast": python_ast}[analyzer]
    run = Run(
        head=diff.head, source="static_analysis", reviewer=analyzer, skipped=diff.skipped.copy()
    )
    out = Findings(runs=[run], warnings=list(dict.fromkeys(files.warnings + diff.warnings)))
    start = monotonic()
    raw = {}
    if not enabled:
        run.status = "disabled"
    else:
        try:
            for path, source in files.contents.items():
                if not path.endswith((".py", ".pyi")):
                    run.skipped.append(path)
                    continue
                lines = source.splitlines()
                run.ranges[path] = diff.added.get(path, []) if changed_only else [1, len(lines)]
                raw[path] = tool(path, source, configuration.strip())
                for n, code, message in raw[path]:
                    if changed_only and n not in run.ranges[path]:
                        continue
                    title, category, suggestion = SQL_RULES.get(
                        code, (code, "quality", "Correct the reported Python violation " + code)
                    )
                    out.findings.append(
                        Issue(
                            location=Location(file=path, start_line=n, end_line=n, side="new"),
                            severity="major" if code in ("syntax", "invalid-syntax") else "minor",
                            category=category,
                            title=title,
                            description=redact(message),
                            evidence=lines[n - 1] if 0 < n <= len(lines) else "",
                            source=run.source,
                            reviewer=analyzer,
                            suggestion=suggestion,
                        )
                    )
            if not run.ranges:
                run.status = "incomplete"
        except (AnalyzerMissing, FileNotFoundError):
            run.status = "unavailable"
            run.errors.append("Install " + analyzer + " in ComfyUI environment")
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired, KeyError) as e:
            run.status = "error"
            run.errors.append(type(e).__name__ + " вЂ” check analyzer configuration and timeout")
    run.seconds = monotonic() - start
    return out, redact(json.dumps(raw)), run.model_dump_json()
