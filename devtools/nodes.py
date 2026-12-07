from . import reporting as rep
from . import review as rev
from . import services as svc
from .analyzers import analyze
from .comparison import compare
from .domain import GitConfig, LLMConfig
from .llm import PRESETS, llm_provider

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}


def register(key, label, category, inputs, outputs, fn, optional=None, output=False, fresh=False):
    def execute(self, **kwargs):
        result = fn(**kwargs)
        return result if isinstance(result, (tuple, dict)) else (result,)

    def schema(cls):
        return {"required": inputs, "optional": optional or {}}

    attrs = dict(
        INPUT_TYPES=classmethod(schema),
        RETURN_TYPES=tuple(outputs.values()),
        RETURN_NAMES=tuple(outputs),
        FUNCTION="execute",
        CATEGORY="DevTools/" + category,
        execute=execute,
        OUTPUT_NODE=output,
        __module__=__name__,
    )
    if fresh:
        attrs["IS_CHANGED"] = classmethod(lambda cls, **kwargs: float("nan"))
    name = "DevTools" + key
    cls = type(name, (), attrs)
    NODE_CLASS_MAPPINGS[name] = cls
    NODE_DISPLAY_NAME_MAPPINGS[name] = label
    return cls


def text(default="", multi=False):
    return ("STRING", {"default": default, "multiline": multi})


def num(default, minimum=0, maximum=100000000):
    return ("INT", {"default": default, "min": minimum, "max": maximum})


def flag(value=True):
    return ("BOOLEAN", {"default": value})


def combo(*choices):
    return (list(choices),)


def socket(key):
    return ("DEVTOOLS_" + key,)


git = socket("GIT_PROVIDER")
llm = socket("LLM_PROVIDER")
cs = socket("CHANGESET")
diff = socket("DIFF")
files = socket("FILES")
req = socket("REQUIREMENTS")
rules = socket("RULES")
ctx = socket("CONTEXT")
find = socket("FINDINGS")
gate = socket("GATE_RESULT")
report = socket("REPORT")
network = dict(
    timeout=("FLOAT", {"default": 30.0, "min": 0.1, "max": 600}), max_retries=num(2, 0, 5)
)
register(
    "Git",
    "Git Provider Config",
    "Providers",
    dict(
        provider=combo("fixture", "github", "gitlab", "local"),
        base_url=text(),
        repository=text(),
        token_env_var=text(),
        local_path=text(),
        **network,
        refresh=num(0),
    ),
    dict(git=git[0]),
    GitConfig,
)
register(
    "LLM",
    "LLM Provider Config",
    "Providers",
    dict(
        provider=combo(
            "openai_compatible", "fixture", *(key for key in PRESETS if key != "openai_compatible")
        ),
        base_url=text(),
        model=text(),
        api_key_env_var=text(),
        temperature=("FLOAT", {"default": 0.0, "min": 0.0, "max": 2.0}),
        max_output_tokens=num(2048, 1),
        context_budget=num(16000, 512),
        **network,
        structured_output_mode=combo("auto", "json_schema", "json_object", "prompt_only"),
        seed=num(-1, -1),
    ),
    dict(llm=llm[0]),
    LLMConfig,
)
register(
    "Models",
    "List Models",
    "Providers",
    dict(llm=llm),
    dict(models="STRING"),
    lambda llm: "\n".join(llm_provider(llm).models()),
    fresh=True,
)
register(
    "Changeset",
    "Load Changeset",
    "Repository",
    dict(
        git=git,
        number=num(1),
        base=text("main"),
        head=text("HEAD"),
        mode=combo("refs", "merge_base", "staged", "unstaged"),
        refresh=num(0),
    ),
    dict(cs=cs[0], description="STRING", title="STRING", count="INT"),
    svc.load,
    fresh=True,
)
patterns = dict(include=text("*"), exclude=text())
register(
    "Diff",
    "Load Git Diff",
    "Repository",
    dict(
        git=git,
        cs=cs,
        **patterns,
        max_files=num(50, 1),
        max_diff_bytes=num(300000, 1),
        generated=flag(False),
        binary=flag(),
    ),
    dict(diff=diff[0], unified="STRING", statistics="STRING", skipped="STRING"),
    svc.parse,
)
register(
    "Files",
    "Load Repository Files",
    "Repository",
    dict(
        git=git,
        cs=cs,
        diff=diff,
        additional=text("", True),
        **patterns,
        tests=flag(),
        parents=flag(),
        max_files=num(50, 1),
        max_bytes=num(100000, 1),
        max_total=num(500000, 1),
    ),
    dict(files=files[0]),
    svc.read_files,
)
register(
    "Requirements",
    "Task Requirements",
    "Context",
    dict(
        mode=combo("combined", "pr", "manual"),
        title=text(),
        description=text("", True),
        acceptance=text("", True),
        constraints=text("", True),
    ),
    dict(requirements=req[0]),
    svc.task,
    dict(cs=cs),
)
register(
    "Rules",
    "Project Rules Loader",
    "Context",
    dict(
        additional=text("", True),
        paths=text("", True),
        language=text("Python"),
        framework=text(),
        load_repository=flag(),
    ),
    dict(rules=rules[0]),
    svc.rules,
    dict(git=git, cs=cs),
)
register(
    "Context",
    "Review Context Builder",
    "Context",
    dict(
        cs=cs,
        diff=diff,
        budget=num(16000, 512),
        strategy=combo("full", "diff", "changed", "related"),
    ),
    dict(ctx=ctx[0], preview="STRING", stats="STRING"),
    svc.build,
    dict(files=files, requirements=req, rules=rules),
)


def reviewer(**kwargs):
    result = rev.review(**kwargs)
    return {"ui": {"summary": [result[1]]}, "result": result}


register(
    "Reviewer",
    "AI Reviewer",
    "Reviewers",
    dict(
        ctx=ctx,
        llm=llm,
        preset=combo(*rev.PROFILES),
        custom=text("", True),
        enabled=flag(),
        max_findings=num(20, 1),
        language=text("ru"),
        instructions=text("", True),
        refresh=num(0),
    ),
    dict(findings=find[0], summary="STRING", stats="STRING"),
    reviewer,
)
register(
    "Static",
    "Static Analyzer",
    "Analyzers",
    dict(
        files=files,
        diff=diff,
        analyzer=combo("python_ast", "ruff"),
        configuration=text(),
        enabled=flag(),
        changed_only=flag(),
    ),
    dict(findings=find[0], raw="STRING", stats="STRING"),
    analyze,
)
register(
    "Merge",
    "Findings Merger",
    "Findings",
    dict(a=find, b=find),
    dict(findings=find[0]),
    lambda **kw: rev.merge(*kw.values()),
    {k: find for k in "cdefgh"},
)
register(
    "Validate",
    "Findings Validator",
    "Findings",
    dict(findings=find, diff=diff, files=files, mode=combo("standard", "strict")),
    dict(verified=find[0], unverified=find[0], rejected=find[0], report="STRING"),
    rev.validate,
)
register(
    "Filter",
    "Findings Filter",
    "Findings",
    dict(
        findings=find,
        minimum=combo(*rev.LEVELS),
        categories=text(),
        sources=text(),
        status=combo("all", "verified", "unverified", "rejected"),
        **patterns,
    ),
    dict(filtered=find[0], excluded=find[0]),
    rev.filter_items,
)
register(
    "Gate",
    "Quality Gate",
    "Logic",
    dict(
        findings=find,
        max_critical=num(0),
        max_major=num(0),
        max_minor=num(10),
        require_static=flag(),
        require_requirements=flag(False),
        fail_incomplete=flag(),
        block_llm=flag(False),
    ),
    dict(gate=gate[0], passed="BOOLEAN", status="STRING", reason="STRING"),
    rev.gate,
)


def lazy(self, condition, true_branch=None, false_branch=None):
    if condition:
        return ["true_branch"] if true_branch is None else []
    return ["false_branch"] if false_branch is None else []


def select(condition, true_branch=None, false_branch=None):
    return true_branch if condition else false_branch


for kind in (git, llm, cs, diff, files, req, rules, ctx, find, gate, report):
    name = kind[0].removeprefix("DEVTOOLS_").title().replace("_", "")
    branch = (kind[0], {"lazy": True})
    switch = register(
        "Switch" + name,
        "Conditional Switch · " + name,
        "Logic",
        dict(condition=("BOOLEAN", {"forceInput": True}), true_branch=branch, false_branch=branch),
        dict(selected=kind[0]),
        select,
    )
    switch.check_lazy_status = lazy

register(
    "Report",
    "Review Report Builder",
    "Reporting",
    dict(cs=cs, findings=find, gate=gate, language=combo("ru", "en"), execution=flag()),
    dict(report=report[0], markdown="STRING", json="STRING", summary="STRING"),
    lambda **kw: rep.build_report(**{"requirements": None, "context_stats": "", **kw}),
    dict(requirements=req, context_stats=("STRING", {"forceInput": True})),
)


def comparison(**kwargs):
    data = compare(**kwargs).model_dump_json()
    return {"ui": {"comparison": [data]}, "result": (data,)}


register(
    "Comparison",
    "Model Comparison",
    "Reporting",
    dict(
        ctx=ctx,
        a=llm,
        b=llm,
        preset=combo("requirements", "quality", "architecture", "orm", "tests", "security"),
        language=text("ru"),
        instructions=text("", True),
        monitor_gpu=flag(),
        refresh=num(0),
    ),
    dict(json="STRING"),
    comparison,
    {"c": llm},
    output=True,
    fresh=True,
)


def dashboard(report):
    return {
        "ui": {"report": [report.model_dump_json()], "markdown": [rep.render(report, "markdown")]},
        "result": (),
    }


register(
    "Dashboard", "Review Dashboard", "Reporting", dict(report=report), {}, dashboard, output=True
)


def save(report, prefix, fmt, enabled):
    if not enabled:
        return {"ui": {"files": []}, "result": ("",)}
    import folder_paths

    name = rep.export(report, prefix, fmt, folder_paths.get_output_directory())
    return {
        "ui": {"files": [{"filename": name, "subfolder": "devtools", "type": "output"}]},
        "result": ("devtools/" + name,),
    }


register(
    "Export",
    "Export Review Report",
    "Reporting",
    dict(
        report=report, prefix=text("review"), fmt=combo("json", "markdown", "html"), enabled=flag()
    ),
    dict(path="STRING"),
    save,
    output=True,
    fresh=True,
)


class Wildcard(str):
    def __ne__(self, other):
        return False


def inspector(value):
    result = rep.inspect_data(value)
    return {"ui": {"text": [result[0]], "bytes": [result[1]]}, "result": result}


register(
    "Inspector",
    "Debug / Data Inspector",
    "Utils",
    dict(value=(Wildcard("*"), {"forceInput": True})),
    dict(text="STRING", bytes="INT"),
    inspector,
    output=True,
)
