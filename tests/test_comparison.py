import json
from contextlib import contextmanager

import httpx

from devtools.comparison import DEMO_HEAD, compare
from devtools.domain import Change, Context, Diff, Files, LLMConfig
from examples.workflows import graph


def context(head=DEMO_HEAD):
    path = "orders.py"
    return Context(
        head=head,
        title="Orders",
        description="",
        requirements="Save orders.",
        diff=Diff(head=head, changes=[Change(path=path)], added={path: [37]}, rows={path: []}),
        files=Files(head=head, contents={path: "\n" * 36 + "    db.commit()\n"}),
        stats={"budget": 16000},
    )


def test_comparison_isolates_errors(monkeypatch):
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        data = kwargs["json"]
        calls.append(data)
        if data["model"] == "offline":
            raise httpx.ConnectError("offline")
        content = "bad"
        if data["model"] == "working":
            finding = dict(
                severity="major",
                category="reliability",
                title="Partial commit",
                description="Transaction failure",
                evidence="db.commit()",
                suggestion="Use atomic writes",
                location=dict(file="orders.py", start_line=37, end_line=37, side="new"),
            )
            content = json.dumps(
                {
                    "findings": [
                        finding,
                        dict(finding, title="Missing", location=None),
                        dict(finding, title="Incorrect", evidence="unknown"),
                    ]
                }
            )
        yield httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"completion_tokens": 30},
            },
        )

    monkeypatch.setattr(httpx, "stream", stream)
    configs = [
        LLMConfig(provider="lm_studio", model=m, max_retries=0)
        for m in ["offline", "invalid", "working"]
    ]
    result = compare(
        context(), configs[0], configs[1], "requirements", "ru", "", False, 0, configs[2]
    )
    assert len(calls) == 3 and calls[0]["messages"] == calls[1]["messages"] == calls[2]["messages"]
    failed, malformed, valid = result.rows
    assert failed.status == "error" and failed.schema_valid is None and failed.matches is None
    assert malformed.schema_valid is False and malformed.tokens_per_second is None
    assert valid.schema_valid and valid.matches == ["Атомарность"] and valid.output_tokens == 30
    assert [f.validation_status for f in valid.findings] == ["verified", "unverified", "rejected"]
    assert valid.gpu_peak_mib is None
    other = compare(context("new"), configs[2], configs[2], "requirements", "ru", "", False, 0)
    assert not other.reference and other.rows[0].matches is None


def test_local_workflow():
    api, _ = graph("model_comparison")
    providers = [n["inputs"] for n in api.values() if n["class_type"] == "DevToolsLLM"]
    assert len({p["model"] for p in providers}) == 3
    assert all(p["provider"] == "lm_studio" and not p["api_key_env_var"] for p in providers)
    assert api["1"]["inputs"]["repository"] == "damirazo/devtools-orders-demo"
    assert api["2"]["inputs"]["number"] == 1
