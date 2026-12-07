"""Run from the package root with python -m examples.workflows."""

import json
from pathlib import Path

from devtools.nodes import NODE_CLASS_MAPPINGS as classes

ROOT = Path(__file__).resolve().parents[1] / "workflows"


def graph(kind):
    api = {}
    nodes = []
    links = []
    groups = []

    def add(name, x, y, **values):
        key = "DevTools" + name
        cls = classes[key]
        schema = cls.INPUT_TYPES()
        i = len(nodes) + 1
        inputs = {}
        widgets = []
        sockets = []
        for group in ("required", "optional"):
            for field, spec in schema[group].items():
                t = spec[0]
                opts = spec[1] if len(spec) > 1 else {}
                if isinstance(t, list) or (
                    t in ("STRING", "INT", "FLOAT", "BOOLEAN") and not opts.get("forceInput")
                ):
                    default = t[0] if isinstance(t, list) else opts["default"]
                    inputs[field] = values.get(field, default)
                    widgets.append(inputs[field])
                    continue
                link = None
                if field in values:
                    origin = values[field]
                    src, slot = origin if isinstance(origin, tuple) else (origin, 0)
                    inputs[field] = [str(src), slot]
                    link = len(links) + 1
                    links.append([link, src, slot, i, len(sockets), t])
                    output = nodes[src - 1]["outputs"][slot]
                    assert output["type"] == t
                    output["links"].append(link)
                else:
                    assert group == "optional", field
                sockets.append(dict(name=field, type=t, link=link))
        api[str(i)] = {"class_type": key, "inputs": inputs}
        outputs = [
            dict(name=k, type=t, links=[], slot_index=j)
            for j, (k, t) in enumerate(zip(cls.RETURN_NAMES, cls.RETURN_TYPES, strict=False))
        ]
        width = 650 if name == "Dashboard" else 330
        height = {
            "Dashboard": 720,
            "Reviewer": 365,
            "Rules": 340,
            "Requirements": 410,
            "LLM": 365,
            "Files": 345,
        }.get(name, max(160, 90 + 30 * (len(widgets) + len(sockets))))
        node = dict(
            id=i,
            type=key,
            pos=[x, y],
            size=[width, height],
            flags={},
            order=i - 1,
            mode=0,
            inputs=sockets,
            outputs=outputs,
            properties={"Node name for S&R": key},
            widgets_values=widgets,
        )
        if name == "Reviewer":
            node["title"] = "AI · " + inputs["preset"]
        nodes.append(node)
        return i

    full = kind == "full"
    mini = kind == "minimal"
    comparison = kind == "model_comparison"
    live = kind == "github_openai" or comparison
    git_options = (
        dict(provider="github", repository="damirazo/devtools-orders-demo")
        if live
        else dict(repository="broken")
    )
    g = add("Git", 0, 0, **git_options)
    c = add("Changeset", 420, 0, git=g)
    d = add("Diff", 840, 0, git=g, cs=c)
    f = add("Files", 1260, 0, git=g, cs=c, diff=d)
    model_options = (
        dict(
            provider="openai",
            model="gpt-5.4-mini",
            api_key_env_var="DEVTOOLS_OPENAI_API_KEY",
            max_output_tokens=4096,
            timeout=120.0,
            max_retries=0,
            structured_output_mode="json_schema",
        )
        if live
        else dict(provider="fixture")
    )
    if not comparison:
        llm = add("LLM", 1260, 950, **model_options)
    optional = {}
    if not mini:
        optional["requirements"] = add("Requirements", 420, 490, cs=c)
        optional["rules"] = add(
            "Rules", 840, 490, git=g, cs=c, framework="SQLite" if live else "Django REST Framework"
        )
    ctx = add("Context", 1680, 420, cs=c, diff=d, files=f, **optional)
    if comparison:
        models = [
            add(
                "LLM",
                2100,
                460 * i,
                provider="lm_studio",
                model=name,
                timeout=300.0,
                max_retries=0,
                max_output_tokens=8192,
                temperature=0.3,
            )
            for i, name in enumerate(("gpt-oss-20b", "qwen/qwen3.8-27b", "google/gemma-4-e4b"))
        ]
        add("Comparison", 2580, 80, ctx=ctx, a=models[0], b=models[1], c=models[2])
        nodes[-1]["size"] = [1040, 990]
        for title, x, w, h, color in [
            ("GitHub · PR #1", -40, 1240, 1015, "#37648a"),
            ("Контекст", 1220, 840, 1015, "#26736d"),
            ("LM Studio", 2060, 410, 1460, "#74578d"),
            ("Сравнение", 2510, 1180, 1260, "#596471"),
        ]:
            groups.append(
                dict(title=title, bounding=[x, -95, w, h], color=color, font_size=24, flags={})
            )
        return api, workflow(nodes, links, groups, 0.29)
    profiles = ["requirements", "architecture", "orm", "tests", "quality"] if full else ["quality"]
    if live:
        profiles = ["requirements"]
    reviews = [
        add("Reviewer", 2100, 440 * j, ctx=ctx, llm=llm, preset=p) for j, p in enumerate(profiles)
    ]
    static = add(
        "Static",
        2100,
        len(profiles) * 440,
        files=f,
        diff=d,
        analyzer="ruff" if full else "python_ast",
    )
    merge = add("Merge", 2520, 320, **dict(zip("abcdefg", reviews + [static], strict=False)))
    val = merge if mini else add("Validate", 2940, 320, findings=merge, files=f, diff=d)
    gate = add("Gate", 3360, 320, findings=val, require_requirements=full or live)
    report = add(
        "Report",
        3780,
        320,
        cs=c,
        findings=val,
        gate=gate,
        context_stats=(ctx, 2),
        **({"requirements": optional["requirements"]} if optional else {}),
    )
    add("Dashboard", 4200, 40, report=report)
    if not mini:
        add("Export", 4200, 900, report=report)
    for label, x, w, h, color in [
        ("Repository", -40, 1240, 920, "#37648a"),
        ("Context & model", 1220, 840, 1420, "#26736d"),
        ("Reviewers", 2060, 400, 440 * (len(profiles) + 1), "#74578d"),
        ("Validation & gate", 2480, 1230, 760, "#966333"),
        ("Report", 3740, 1160, 1240, "#596471"),
    ]:
        groups.append(
            dict(title=label, bounding=[x, -95, w, h + 95], color=color, font_size=24, flags={})
        )
    return api, workflow(nodes, links, groups, 0.21)


def workflow(nodes, links, groups, scale):
    return dict(
        last_node_id=len(nodes),
        last_link_id=len(links),
        nodes=nodes,
        links=links,
        groups=groups,
        config={},
        extra={"ds": {"scale": scale, "offset": [345, 525]}},
        version=0.4,
    )


if __name__ == "__main__":
    for kind in ("full", "minimal", "offline", "api", "github_openai", "model_comparison"):
        api, ui = graph("offline" if kind == "api" else kind)
        (ROOT / f"code_review_{kind}.json").write_text(
            json.dumps(api if kind == "api" else ui, indent=2, ensure_ascii=False) + "\n",
            encoding="utf8",
        )
