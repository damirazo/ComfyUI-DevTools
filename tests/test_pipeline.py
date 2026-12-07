import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from devtools import reporting as rep
from devtools import review as r
from devtools import services as s
from devtools.analyzers import analyze
from devtools.domain import Change, Files, GitConfig, LLMConfig, Report, Requirements, Response
from devtools.nodes import NODE_CLASS_MAPPINGS as classes
from devtools.security import ReportError, sensitive
from examples.workflows import graph


def demo(version="broken"):
    g = GitConfig(repository=version)
    cs = s.load(g, 1, "", "", "", 0)[0]
    d = s.parse(g, cs)[0]
    files = s.read_files(g, cs, d)
    ctx = s.build(cs, d, 16000, "full", files)[0]
    return cs, d, files, ctx


def ai(ctx, preset="quality", enabled=True):
    return r.review(ctx, LLMConfig(), preset, "", enabled, 10, "ru", "", 0)[0]


def gate(group, block=False, required=True):
    return r.gate(group, 0, 0, 10, required, False, True, block)[0]


@pytest.mark.parametrize(
    "version,expected,count", [("broken", "NEEDS_HUMAN_REVIEW", 6), ("fixed", "PASSED", 0)]
)
def test_integration(version, expected, count, tmp_path):
    cs, d, files, ctx = demo(version)
    static = analyze(files, d, "ruff", "", True, True)[0]
    group = r.merge(static, *(ai(ctx, p) for p in r.PROFILES[:5]))
    verified, unknown, rejected, _ = r.validate(group, d, files, "strict")
    assert not unknown.findings and not rejected.findings
    assert len(verified.findings) == count and gate(verified).status == expected
    if count:
        assert gate(verified, True).status == "CHANGES_REQUESTED"
    report, md, raw, _ = rep.build_report(cs, None, verified, gate(verified), "{}", "ru", True)
    assert report.provider == "fixture" and report.execution_included
    assert not rep.build_report(cs, None, verified, gate(verified), "{}", "ru", False)[
        0
    ].execution_included
    assert Report.model_validate_json(raw) == report and expected in md
    for fmt in ("json", "html", "markdown"):
        name = rep.export(report, "orders", fmt, tmp_path / "output")
        assert expected in (tmp_path / "output/devtools" / name).read_text(encoding="utf8")
    with pytest.raises(ReportError):
        rep.export(report, "../bad", "json", tmp_path)


def test_lines():
    rows, partial = s.rows("@@ -3,2 +7,3 @@ context\n a\n-b\n+c\n+d\n@@ -11 +20 @@\n x\n")
    assert [(i.old, i.new) for i in rows] == [(3, 7), (4, None), (None, 8), (None, 9), (11, 20)]
    assert not partial
    assert s.rows("@@ -1,2 +1,2 @@\n x")[1]


def test_filter_paths_budget():
    cs, d, f, ctx = demo()
    cs.changes.extend(
        [
            Change(path=".env", patch="password"),
            Change(path="x.min.js"),
            Change(path="x", binary=True),
        ]
    )
    diff, raw, stats, skipped = s.parse(cs.git, cs, max_files=1, binary=False)
    assert "password" not in raw and "sensitive" in skipped and json.loads(stats)["files"] == 1
    assert diff.warnings
    ctx = s.build(*demo()[:2], 512, "full", f, Requirements(text="x" * 1000))[0]
    assert (
        ctx.warnings
        and len(ctx.chunks) > 1
        and all(len(p) <= 512 and "File " in p for p in ctx.chunks)
    )


def test_merge_filter_validate():
    _, d, f, ctx = demo()
    a = ai(ctx)
    b = a.model_copy(deep=True)
    b.findings[0].sources = ["llm/custom"]
    group = r.merge(a, b)
    assert len(group.findings) == 1 and len(group.findings[0].sources) == 2
    assert len(a.findings[0].sources) == 1
    kept, removed = r.filter_items(group, "major", "correctness", "custom", "all", "**/*.py", "")
    assert kept.findings and not removed.findings
    item = group.findings[0]
    assert r.verify(item, d, f, "strict") == "verified"
    item.evidence = "absent"
    assert r.verify(item, d, f, "standard") == "rejected"
    item.location = None
    assert r.verify(item, d, f, "standard") == "unverified"
    assert gate(group, required=False).status == "NEEDS_HUMAN_REVIEW"


def test_analyzer_failure(monkeypatch):
    _, d, f, ctx = demo()
    monkeypatch.setattr("devtools.analyzers.shutil.which", lambda _: None)
    unavailable = analyze(f, d, "ruff", "", True, True)[0]
    assert unavailable.runs[0].status == "unavailable"
    assert gate(unavailable).status == "ERROR"
    assert gate(r.merge(ai(ctx), unavailable), required=False).status == "INCOMPLETE"
    ctx.requirements = ""
    assert ai(ctx, "requirements").runs[0].status == "incomplete"
    assert ai(ctx, enabled=False).runs[0].status == "disabled"


def test_ast_no_execution():
    _, d, _, _ = demo()
    f = Files(contents={"example.py": "raise RuntimeError()\ndef test(arg=[]): pass"})
    out = analyze(f, d, "python_ast", "", True, False)[0]
    assert out.findings[0].title == "mutable_default"


def test_inspection(monkeypatch):
    monkeypatch.setenv("DEVTOOLS_GITHUB_TOKEN", "topsecret123")
    data, n = rep.inspect_data(
        {"token": "private-value", "patch": "password=foo topsecret123", "local_path": "C:/private"}
    )
    assert n == len(data.encode()) and all(
        word not in data for word in ("private", "foo", "topsecret123")
    )
    assert all(
        sensitive(p) for p in [".env", "api/.env.dev", "id_rsa", "auth/key.pem", "credentials.json"]
    )
    with pytest.raises(ValidationError):
        Response.model_validate({"findings": [{"severity": "high"}]})


@pytest.mark.parametrize(
    "kind", ["full", "offline", "minimal", "api", "github_openai", "model_comparison"]
)
def test_workflow(kind):
    api, ui = graph("offline" if kind == "api" else kind)
    saved = json.loads(
        (Path(__file__).parents[1] / "workflows" / f"code_review_{kind}.json").read_text(
            encoding="utf8"
        )
    )
    assert saved == (api if kind == "api" else ui)
    assert all(n["class_type"] in classes for n in api.values())
    if kind == "minimal":
        assert 8 <= len(api) <= 12
    assert classes["DevToolsChangeset"].IS_CHANGED() != classes["DevToolsChangeset"].IS_CHANGED()
    assert classes["DevToolsSwitchFindings"]().check_lazy_status(False) == ["false_branch"]


def test_snapshot_and_missing_requirements():
    cs, d, files, ctx = demo()
    next_cs, next_diff, next_files, _ = demo("fixed")
    with pytest.raises(ValueError):
        s.build(next_cs, d, 5000, "full", files)
    with pytest.raises(ValueError):
        r.validate(ai(ctx), next_diff, next_files, "standard")
    ctx.demo = False
    assert ai(ctx).runs[0].status == "incomplete"
    assert not s.task("manual", "title", "", "", "", cs).text
    assert "atomic" in s.task("combined", "", "more", "", "", cs).text


def test_old_side_and_deleted():
    cs, *_ = demo()
    cs.changes = [Change(path="old.py", status="removed", patch="@@ -3 +2,0 @@\n-return 1")]
    d, raw, _, _ = s.parse(cs.git, cs)
    assert "+++ /dev/null" in raw and d.rows["old.py"][0].old == 3
    issue = ai(demo()[3]).findings[0]
    issue.location.file = "old.py"
    issue.location.start_line = issue.location.end_line = 3
    issue.evidence = "return 1"
    assert r.verify(issue, d, Files(), "strict") == "rejected"
    issue.location.side = "old"
    assert r.verify(issue, d, Files(), "strict") == "verified"


def test_redaction_and_html():
    cs, d, f, ctx = demo()
    cs.title = "<script>alert(1)</script>"
    group = ai(ctx)
    report = rep.build_report(cs, None, group, gate(group, required=False), "{}", "en", True)[0]
    assert "<script>" not in rep.render(report, "html")
    assert (
        "PRIVATE KEY"
        not in rep.inspect_data("-----BEGIN PRIVATE KEY-----\ntext\n-----END PRIVATE KEY-----")[0]
    )


def test_sql_loop_checks():
    from devtools.analyzers import python_ast

    source = """def fetch(conn, key):
    return conn.execute('SELECT sku FROM lines WHERE id=?', (key,)).fetchall()

def write(conn, rows):
    for row in rows:
        conn.execute('INSERT INTO lines VALUES (?)', row)
        conn.commit()

def read(conn):
    for (key,) in conn.execute('SELECT id FROM parent'):
        yield_rows = fetch(conn, key)
"""
    assert {(n, code) for n, code, _ in python_ast("example.py", source, "")} == {
        (7, "sql_commit_in_loop"),
        (11, "sql_select_in_loop"),
    }
    assert len(python_ast("example.py", source, "sql_select_in_loop")) == 1
    safe = source.replace("        conn.commit()", "    conn.commit()").replace(
        "fetch(conn, key)", "cached(key)"
    )
    assert not python_ast("example.py", safe, "")
