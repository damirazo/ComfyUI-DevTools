import json
import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from .domain import Changeset, Context, Diff, Files, GitConfig, Requirements, Row, Rules
from .git import git_provider
from .security import BudgetExceeded, IncompleteDiff, redact, sensitive


def tokens(value):
    return [x.strip() for x in re.split("[,\n]", value) if x.strip()]


def matches(path, include, exclude):
    def hit(patterns):
        return any(
            fnmatchcase(path, p) or (p.startswith("**/") and fnmatchcase(path, p[3:]))
            for p in tokens(patterns)
        )

    return (not include.strip() or hit(include)) and not hit(exclude)


def load(
    git: GitConfig, number: int, base: str, head: str, mode: str, refresh: int
) -> tuple[Changeset, str, str, int]:
    cs = git_provider(git).load(number, base, head, mode)
    cs.description = redact(cs.description)
    cs.title = redact(cs.title)
    for c in cs.changes:
        if sensitive(c.path) or sensitive(c.old_path):
            c.patch = ""
            c.incomplete = True
        else:
            c.patch = redact(c.patch)
    return cs, cs.description, cs.title, len(cs.changes)


def rows(patch: str) -> tuple[list[Row], bool]:
    old = new = None
    left = right = 0
    result = []
    partial = False
    for row in patch.split("\n"):
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", row)
        if m:
            partial |= bool(left or right)
            old, left, new, right = int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)
        elif old is not None and row.startswith(("+", "-", " ")):
            a, b = row[0] != "+", row[0] != "-"
            result.append(Row(old=old if a else None, new=new if b else None, text=row[1:]))
            old += a
            new += b
            left -= a
            right -= b
    return result, bool(partial or left or right or (patch and old is None))


def parse(
    git,
    cs,
    include="*",
    exclude="",
    max_files=50,
    max_diff_bytes=300000,
    generated=False,
    binary=True,
):
    if cs.git != git:
        raise IncompleteDiff("Changeset provider mismatch")
    diff = Diff(head=cs.head, changes=[], added={}, warnings=cs.warnings.copy())
    patches = []
    size = 0
    for c in cs.changes:
        path = c.path
        reason = ""
        before = "/dev/null" if c.status == "added" else "a/" + (c.old_path or path)
        after = "/dev/null" if c.status == "removed" else "b/" + path
        patch = f"--- {before}\n+++ {after}\n{c.patch.rstrip(chr(10))}\n"
        n = len(patch.encode())
        if sensitive(path) or sensitive(c.old_path):
            reason = "sensitive"
        elif not matches(path, include, exclude):
            reason = "filter"
        elif not generated and matches(
            path, "*.min.*,*.generated.*,*/vendor/*,vendor/*,*.lock,package-lock.json,dist/*", ""
        ):
            reason = "generated"
        elif c.binary and not binary:
            reason = "binary"
        elif len(diff.changes) >= max_files or size + n > max_diff_bytes:
            reason = "limit"
        if reason:
            diff.skipped.append(f"{path} ({reason})")
            continue
        size += n
        patches.append(patch)
        diff.changes.append(c)
        parsed, partial = rows(c.patch)
        diff.rows[path] = parsed
        diff.added[path] = [r.new for r in parsed if r.old is None]
        if partial or c.incomplete or (not c.patch and c.status != "renamed"):
            diff.warnings.append(f"Incomplete patch: {path}")
    diff.warnings.extend("Skipped: " + p for p in diff.skipped)
    return (
        diff,
        "".join(patches),
        json.dumps(
            {
                "files": len(patches),
                "bytes": size,
                "added": sum(map(len, diff.added.values())),
                "removed": sum(r.new is None for group in diff.rows.values() for r in group),
                "warnings": diff.warnings,
            }
        ),
        "\n".join(diff.skipped),
    )


def read_files(
    git,
    cs,
    diff,
    additional="",
    include="*",
    exclude="",
    tests=True,
    parents=True,
    max_files=50,
    max_bytes=100000,
    max_total=500000,
):
    if cs.git != git or cs.head != diff.head:
        raise ValueError("Provider or revision mismatch")
    provider = git_provider(git)
    files = Files(head=cs.head)
    paths = [c.path for c in diff.changes if c.status != "removed" and not c.binary]
    try:
        tree = provider.tree(cs.head, 12, 5000, cs.head_repo) if tests or parents else []
    except (ValueError, OSError, RuntimeError):
        tree = []
        files.warnings.append("Repository tree unavailable")
    stems = {PurePosixPath(p).stem for p in paths}
    test_names = {n for s in stems for n in ("test_" + s, s + "_test")}
    related = [p for p in tree if PurePosixPath(p).stem in test_names]
    configs = [
        p
        for p in tree
        if p in ("pyproject.toml", "setup.cfg", "pytest.ini", "package.json", ".editorconfig")
    ]
    modules = [
        p for p in tree if p.endswith("/__init__.py") and any(q.startswith(p[:-11]) for q in paths)
    ]
    candidates = (
        paths
        + (related if tests else [])
        + configs
        + (modules if parents else [])
        + tokens(additional)
    )
    for path in dict.fromkeys(candidates):
        if (
            sensitive(path)
            or not matches(path, include, exclude)
            or len(files.contents) >= max_files
        ):
            files.warnings.append("Skipped file: " + path)
            continue
        try:
            data = provider.read(path, cs.head, cs.head_repo)
            n = len(data.encode())
            if "\0" in data or n > min(max_bytes, max_total):
                raise ValueError()
        except (ValueError, OSError, RuntimeError) as exc:
            files.warnings.append(
                f"Unavailable, binary or over limit: {path} ({type(exc).__name__})"
            )
        else:
            files.contents[path] = redact(data)
            max_total -= n
    return files


def task(mode, title, description, acceptance, constraints, cs=None):
    manual = (
        "\n".join(filter(None, [title, description, acceptance, constraints]))
        if any(x.strip() for x in (description, acceptance, constraints))
        else ""
    )
    return Requirements(
        text=redact(
            "\n".join(
                filter(
                    None,
                    [
                        cs.description if cs and mode != "manual" else "",
                        manual if mode != "pr" else "",
                    ],
                )
            ).strip()
        )
    )


def rules(additional, paths, language, framework, load_repository, git=None, cs=None):
    parts = [language, framework, additional]
    warnings = []
    if load_repository:
        if not cs:
            warnings.append("Missing changeset for rules")
        else:
            provider = git_provider(git or cs.git)
            if git and git != cs.git:
                raise ValueError("Provider mismatch")
            try:
                tree = set(provider.tree(cs.head, 12, 5000, cs.head_repo))
            except (ValueError, RuntimeError, OSError):
                tree = set()
                warnings.append("Rules tree unavailable")
            candidates = ["AGENTS.md", "CONTRIBUTING.md", "pyproject.toml", ".editorconfig"]
            candidates.extend(
                str(d / "AGENTS.md") for c in cs.changes for d in PurePosixPath(c.path).parents
            )
            for p in dict.fromkeys([p for p in candidates if p in tree] + tokens(paths)):
                try:
                    if sensitive(p):
                        raise ValueError()
                    data = provider.read(p, cs.head, cs.head_repo)
                    if len(data) > 50000:
                        raise ValueError()
                    parts.append(p + "\n" + data)
                except (ValueError, RuntimeError, OSError):
                    warnings.append("Rule unavailable: " + p)
    return Rules(text=redact("\n".join(parts)), warnings=warnings)


@dataclass
class Part:
    text: str
    rows: list[tuple[str, str, Row]] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


def chunks(ctx: Context, budget: int) -> tuple[list[Part], list[str]]:
    if budget < 256:
        raise BudgetExceeded("Increase context budget")
    warnings = list(ctx.diff.warnings) + ctx.files.warnings
    if len(ctx.title) > 100:
        warnings.append("Title truncated")
    prefix = f"Snapshot: {ctx.head}\n{ctx.title[:100]}\n"
    for key, data in [("Requirements", ctx.requirements), ("Rules", ctx.rules)]:
        cap = budget // 5
        if len(data) > cap:
            warnings.append(key + " truncated")
        prefix += key + ": " + data[:cap] + "\n"
    room = budget - len(prefix)
    if room < 64:
        raise BudgetExceeded("Increase context budget for file headers")
    result = []
    for c in ctx.diff.changes:
        path = c.path
        header = f"File {path} ({c.status}, old {c.old_path or path}) · old/new\n"
        if len(header) + 32 >= room:
            warnings.append("Path exceeds budget: " + path)
            continue
        current = Part(header)
        for r in ctx.diff.rows[path]:
            line = f"{r.old or '-'}/{r.new or '-'} {r.text}\n"
            if len(current.text) + len(line) > room and current.rows:
                result.append(current)
                current = Part(header)
            if len(line) > room - len(header):
                warnings.append("Long line clipped: " + path)
                line = line[: room - len(header)]
            current.text += line
            current.rows.append((path, c.old_path or path, r))
        result.append(current)
    packed = []
    for part in result:
        if packed and len(packed[-1].text) + len(part.text) <= room:
            packed[-1].text += part.text
            packed[-1].rows.extend(part.rows)
        else:
            packed.append(part)
    result = packed or [Part("")]
    for part in result:
        part.text = prefix + part.text
    for path, data in ctx.files.contents.items():
        section = f"\nContext {path}\n{data}"
        used = False
        for piece in result:
            if len(piece.text) + len(section) <= budget:
                piece.text += section
                piece.files.append(path)
                used = True
        if not used:
            warnings.append("Excluded context file: " + path)
    return result, list(dict.fromkeys(warnings))


def build(
    cs: Changeset,
    diff: Diff,
    budget: int,
    strategy: str,
    files: Files | None = None,
    requirements: Requirements | None = None,
    rules: Rules | None = None,
) -> tuple[Context, str, str]:
    if (
        diff.head != cs.head
        or (files and files.head != cs.head)
        or any(c not in cs.changes for c in diff.changes)
    ):
        raise ValueError("Diff does not match changeset")
    chosen = Files()
    if files and strategy != "diff":
        chosen = files.model_copy(deep=True)
        if strategy == "changed":
            chosen.contents = {k: v for k, v in chosen.contents.items() if k in diff.rows}
        if strategy == "related":
            chosen.contents = {
                k: v
                for k, v in chosen.contents.items()
                if k in diff.rows or "test" in k or k.endswith("__init__.py")
            }
    ctx = Context(
        demo=cs.git.provider == "fixture",
        title=cs.title,
        head=cs.head,
        description=cs.description,
        diff=diff,
        files=chosen,
        requirements=requirements.text if requirements else cs.description,
        rules=rules.text if rules else "",
    )
    parts, ctx.warnings = chunks(ctx, budget)
    ctx.chunks = [part.text for part in parts]
    if rules:
        ctx.warnings.extend(rules.warnings)
    ctx.stats = {
        "budget": budget,
        "strategy": strategy,
        "chunks": len(ctx.chunks),
        "chars": sum(map(len, ctx.chunks)),
        "files": list(chosen.contents),
        "excluded": [k for k in files.contents if k not in chosen.contents] if files else [],
        "warnings": ctx.warnings,
    }
    return ctx, "\n---\n".join(ctx.chunks), json.dumps(ctx.stats, ensure_ascii=False)
