import base64
import hashlib
import os
import subprocess
from difflib import unified_diff
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from .domain import Change, Changeset, GitConfig
from .http import credential, request
from .security import allowed, local_root

DEMO = Path(__file__).parent / "demo"


class GitProvider(Protocol):
    def metadata(self) -> dict: ...
    def load(self, number: int, base: str, head: str, mode: str) -> Changeset: ...
    def read(self, path: str, sha: str, repo: str = "") -> str: ...
    def tree(self, sha: str, depth: int, limit: int, repo: str = "") -> list[str]: ...


def component(value):
    if value in ("", ".", "..") or "\\" in value or "\x00" in value:
        raise ValueError("Invalid repository or file path")
    return quote(value, safe="")


def encoded(path):
    return "/".join(map(component, path.split("/")))


class Fixture:
    def __init__(self, c: GitConfig):
        self.c = c

    def metadata(self):
        return {"name": "demo/orders"}

    def load(self, number: int, base: str, head: str, mode: str) -> Changeset:
        version = "fixed" if self.c.repository == "fixed" else "broken"
        changes = []
        for path in self.tree(version, 2, 100):
            patch = "".join(unified_diff([], self.read(path, version).splitlines(True)))
            changes.append(Change(path=path, patch=patch[patch.index("@@") :], status="added"))
        return Changeset(
            number=1,
            git=self.c,
            title="Demo · Orders API",
            description="Only create, list and retrieve orders. Creation must be atomic and idempotent by key. Reject empty items with HTTP 400. Avoid N+1 queries.",
            base="empty",
            head=version,
            changes=changes,
        )

    def read(self, path: str, sha: str, repo: str = "") -> str:
        if path not in self.tree(sha, 2, 100):
            raise ValueError("Unknown fixture")
        return (DEMO / sha / Path(path).name).read_text(encoding="utf8")

    def tree(self, sha: str, depth: int, limit: int, repo: str = "") -> list[str]:
        if sha not in ("broken", "fixed"):
            return []
        return (
            ["orders/" + p.name for p in sorted((DEMO / sha).glob("*.py"))][:limit]
            if depth >= 2
            else []
        )


class Remote:
    def __init__(self, c: GitConfig):
        self.c = c
        self.base = c.base_url or self.default
        allowed(self.base, "git")
        token = credential(c.token_env_var, self.base)
        self.headers = self.auth(token) if token else {}
        self.root = self.project(c.repository)

    def get(self, path="", repo="", **params):
        return request(
            self.c, (self.project(repo) if repo else self.root) + path, self.headers, params=params
        )

    def metadata(self):
        return self.get().json()

    def pages(self, path, **params):
        for page in range(1, 101):
            r = self.get(path, page=page, per_page=100, **params)
            items = r.json()
            yield from items
            if not items or (
                len(items) < 100 and not r.headers.get("x-next-page") and "next" not in r.links
            ):
                return
            if r.headers.get("x-next-page") == "":
                return
        raise ValueError("Pagination limit reached")


class GitHub(Remote):
    default = "https://api.github.com"

    def project(self, repo):
        if repo.count("/") != 1:
            raise ValueError("Expected owner/repo")
        return self.base + "/repos/" + encoded(repo)

    def auth(self, t):
        return {"Authorization": "Bearer " + t}

    def load(self, number: int, base: str, head: str, mode: str) -> Changeset:
        path = f"/pulls/{number}"
        info = self.get(path).json()
        b, h = info["base"], info["head"]
        changes = [
            Change(
                path=f["filename"],
                old_path=f.get("previous_filename", ""),
                patch=f.get("patch") or "",
                status=f["status"],
                binary=not f.get("patch") and f.get("changes") == 0,
                incomplete=not f.get("patch"),
            )
            for f in self.pages(path + "/files")
        ]
        warnings = []
        if len(changes) < info.get("changed_files", 0) or len(changes) >= 3000:
            warnings.append("GitHub file list may be truncated (3000-file API limit)")
        latest = self.get(path).json()
        if any(latest[k]["sha"] != info[k]["sha"] for k in ("base", "head")):
            raise ValueError("PR changed during loading, refresh")
        return Changeset(
            number=number,
            git=self.c,
            title=info["title"],
            description=info.get("body") or "",
            base=b["sha"],
            head=h["sha"],
            source=h["ref"],
            target=b["ref"],
            head_repo=(h.get("repo") or {}).get("full_name", ""),
            changes=changes,
            warnings=warnings,
        )

    def read(self, path: str, sha: str, repo: str = "") -> str:
        data = self.get("/contents/" + encoded(path), repo, ref=sha).json()
        if data.get("encoding") != "base64":
            raise ValueError("Content unavailable or too large")
        return base64.b64decode(data["content"]).decode()

    def tree(self, sha: str, depth: int, limit: int, repo: str = "") -> list[str]:
        data = self.get("/git/trees/" + component(sha), repo, recursive=1).json()
        if data.get("truncated"):
            raise ValueError("GitHub tree truncated")
        return [
            f["path"] for f in data["tree"] if f["type"] == "blob" and f["path"].count("/") < depth
        ][:limit]


class GitLab(Remote):
    default = "https://gitlab.com/api/v4"

    def project(self, repo):
        encoded(repo)
        return self.base + "/projects/" + component(repo)

    def auth(self, t):
        return {"PRIVATE-TOKEN": t}

    def load(self, number: int, base: str, head: str, mode: str) -> Changeset:
        path = f"/merge_requests/{number}"
        info = self.get(path).json()
        refs = info.get("diff_refs") or {}
        if not refs.get("head_sha") or not refs.get("base_sha"):
            raise ValueError("MR diff refs unavailable, retry later")
        changes = []
        for f in self.pages(path + "/diffs"):
            status = next(
                (
                    s
                    for k, s in [
                        ("deleted_file", "removed"),
                        ("new_file", "added"),
                        ("renamed_file", "renamed"),
                    ]
                    if f.get(k)
                ),
                "modified",
            )
            changes.append(
                Change(
                    path=f["new_path"],
                    old_path=f["old_path"],
                    patch=f.get("diff") or "",
                    status=status,
                    incomplete=bool(f.get("collapsed") or f.get("too_large") or not f.get("diff")),
                )
            )
        count = str(info.get("changes_count") or "")
        partial = (
            info.get("overflow")
            or count.endswith("+")
            or (count.isdigit() and int(count) > len(changes))
        )
        if self.get(path).json().get("diff_refs") != refs:
            raise ValueError("MR changed during loading, refresh")
        return Changeset(
            number=number,
            git=self.c,
            title=info["title"],
            description=info.get("description") or "",
            base=refs["base_sha"],
            head=refs["head_sha"],
            source=info["source_branch"],
            target=info["target_branch"],
            head_repo=str(info.get("source_project_id") or ""),
            changes=changes,
            warnings=["GitLab diff may be truncated"] if partial else [],
        )

    def read(self, path: str, sha: str, repo: str = "") -> str:
        encoded(path)
        return self.get(
            "/repository/files/" + component(path) + "/raw", repo, ref=sha
        ).content.decode()

    def tree(self, sha: str, depth: int, limit: int, repo: str = "") -> list[str]:
        out = []
        for f in self.pages("/repository/tree", repo=repo, ref=sha, recursive="true"):
            if f["type"] == "blob" and f["path"].count("/") < depth:
                out.append(f["path"])
            if len(out) >= limit:
                break
        return out


class Local:
    def __init__(self, c: GitConfig):
        self.c = c
        if not c.local_path:
            raise ValueError("Specify local Git root")
        self.root = local_root(c.local_path)
        self.overrides = []
        for key in self.git("config", "--name-only", "--list").splitlines():
            if key.startswith("filter.") and key.endswith(
                (".clean", ".smudge", ".process", ".required")
            ):
                self.overrides.extend(
                    ["-c", key + ("=false" if key.endswith(".required") else "=")]
                )
        if self.git("rev-parse", "--show-prefix").strip():
            raise ValueError("Specify repository root")

    def git(self, *args: str) -> str:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "--literal-pathspecs",
                "-c",
                "core.fsmonitor=false",
                *getattr(self, "overrides", []),
                *args,
            ],
            cwd=self.root,
            check=False,
            capture_output=True,
            timeout=self.c.timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"},
        )
        if result.returncode:
            raise ValueError("Git read failed. Check repository, refs and file paths.")
        return result.stdout.decode("utf-8", errors="replace" if "diff" in args else "strict")

    def metadata(self):
        return {"name": self.root.name, "head": self.resolve("HEAD")}

    def resolve(self, ref):
        return self.git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()

    def tree(self, sha: str, depth: int, limit: int, repo: str = "") -> list[str]:
        args = (
            ["ls-files"]
            if sha.startswith(("index:", "work:"))
            else ["ls-tree", "--name-only", "-r"]
        )
        paths = self.git(
            *args, "-z", *([] if args[0] == "ls-files" else [self.resolve(sha)])
        ).split("\0")
        return [p for p in paths if p and p.count("/") < depth][:limit]

    def diff(self, *args):
        return self.git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--find-renames",
            "--ignore-submodules=all",
            *args,
        )

    def fingerprint(self, staged):

        data = self.diff("--binary", *(["--cached"] if staged else []), "--")
        if not staged:
            data = self.git("ls-files", "--stage", "-z") + "\0" + data
        return ("index:" if staged else "work:") + hashlib.sha256(data.encode()).hexdigest()

    def read(self, path: str, sha: str, repo: str = "") -> str:
        encoded(path)
        if sha.startswith(("index:", "work:")):
            staged = sha.startswith("index:")
            if self.fingerprint(staged) != sha:
                raise ValueError("Local changes changed, refresh")
            if staged:
                return self.git("cat-file", "blob", ":" + path)
            if "\\" in path or ":" in path:
                raise ValueError("Invalid worktree path")
            self.git("ls-files", "--error-unmatch", "--", path)
            p = (self.root / path).resolve(strict=True)
            if not p.is_relative_to(self.root) or p != self.root / path:
                raise ValueError("Unsafe worktree path")
            data = p.read_text(encoding="utf8")
            if self.fingerprint(False) != sha:
                raise ValueError("Working tree changed, refresh")
            return data
        return self.git("cat-file", "blob", self.resolve(sha) + ":" + path)

    def load(self, number: int, base: str, head: str, mode: str) -> Changeset:
        if mode in ("staged", "unstaged"):
            staged = mode == "staged"
            b = self.resolve("HEAD") if staged else self.fingerprint(True)
            h = self.fingerprint(staged)
            args = ["--cached", b] if staged else []
        else:
            b, h = self.resolve(base), self.resolve(head or "HEAD")
            if mode == "merge_base":
                b = self.git("merge-base", b, h).strip()
            args = [b, h]
        entries = self.diff("--name-status", "-z", *args, "--").split("\0")
        changes = []
        it = iter(entries[:-1])
        for code in it:
            old = next(it)
            path = next(it) if code.startswith("R") else old
            raw = self.diff(*args, "--", old, path)
            start = raw.find("\n@@ ")
            changes.append(
                Change(
                    path=path,
                    old_path=old,
                    binary="Binary files " in raw,
                    status={"R": "renamed", "A": "added", "D": "removed"}.get(code[0], "modified"),
                    patch=raw[start + 1 :] if start >= 0 else "",
                    incomplete=start < 0 and not code.startswith("R"),
                )
            )
        if mode in ("staged", "unstaged") and h != self.fingerprint(staged):
            raise ValueError("Local changes changed, refresh")
        return Changeset(
            git=self.c,
            title=f"Local {mode}",
            base=b,
            head=h,
            source=head,
            target=base,
            changes=changes,
        )


def git_provider(config: GitConfig) -> GitProvider:
    return {"fixture": Fixture, "local": Local, "github": GitHub, "gitlab": GitLab}[
        config.provider
    ](config)


def file_links(cs, results):
    if cs.git.provider not in ("github", "gitlab"):
        return {}
    hub = cs.git.provider == "github"
    base = cs.git.base_url or (GitHub.default if hub else GitLab.default)
    origin = (
        "https://github.com"
        if base == GitHub.default
        else base.removesuffix("/api/v3").removesuffix("/api/v4")
    )
    links = {}
    for i in results.findings:
        loc = i.location
        if not loc:
            continue
        repo = cs.git.repository
        if hub and cs.head_repo and loc.side == "new":
            repo = cs.head_repo
        if not hub and repo.isdigit():
            continue
        sha = cs.head if loc.side == "new" else cs.base
        links[i.id] = (
            origin
            + "/"
            + encoded(repo)
            + ("/blob/" if hub else "/-/blob/")
            + component(sha)
            + "/"
            + quote(loc.file)
            + "#L"
            + str(loc.start_line)
        )
    return links
