import subprocess
from contextlib import contextmanager

import httpx
import pytest

from devtools.domain import GitConfig, LLMConfig
from devtools.git import git_provider
from devtools.llm import llm_provider
from devtools.security import (
    AuthenticationError,
    InvalidResponse,
    NetworkTimeout,
    PermissionDenied,
    RateLimit,
)
from devtools.services import load, parse


@pytest.fixture
def http(monkeypatch):
    calls = []
    replies = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append((method, url, kwargs))
        assert kwargs["follow_redirects"] is False
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        yield reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr("devtools.http.time.sleep", lambda _: None)
    return replies, calls


def test_github_fork_pages(http):
    replies, calls = http
    info = {
        "title": "test",
        "head": {"ref": "feat", "sha": "h", "repo": {"full_name": "fork/a"}},
        "base": {"ref": "main", "sha": "b"},
        "changed_files": 3,
    }
    replies.extend(
        [
            info,
            httpx.Response(
                200,
                json=[{"filename": "a", "status": "removed"}],
                headers={"link": '<https://other.example/>; rel="next"'},
            ),
            [{"filename": "b", "previous_filename": "c", "status": "renamed"}],
            info,
            {"encoding": "base64", "content": "YQ=="},
        ]
    )
    g = GitConfig(provider="github", repository="org/a")
    c = load(g, 12, "", "", "", 0)[0]
    assert c.warnings and c.changes[1].old_path == "c" and c.changes[0].incomplete
    assert calls[2][2]["params"]["page"] == 2
    assert git_provider(g).read("dir/a b", c.head, c.head_repo) == "a"
    assert calls[-1][1] == "https://api.github.com/repos/fork/a/contents/dir/a%20b"
    assert all(x[0] == "GET" for x in calls)


def test_pr_race(http):
    info = {"title": "t", "head": {"sha": "a"}, "base": {"sha": "b"}}
    http[0].extend([info, [], dict(info, head={"sha": "new"})])
    with pytest.raises(ValueError, match="changed"):
        git_provider(GitConfig(provider="github", repository="org/a")).load(1, "", "", "")


def test_gitlab(http):
    replies, calls = http
    info = {
        "title": "t",
        "source_branch": "a",
        "target_branch": "b",
        "diff_refs": {"head_sha": "h", "base_sha": "b"},
        "changes_count": "1000+",
    }
    replies.extend(
        [
            info,
            [
                {"old_path": "a", "new_path": "b", "renamed_file": True, "collapsed": True},
                {"old_path": "d", "new_path": "d", "too_large": True, "deleted_file": True},
            ],
            info,
            httpx.Response(200, text="code"),
        ]
    )
    g = GitConfig(provider="gitlab", repository="group/sub/repo")
    c = git_provider(g).load(4, "", "", "")
    assert c.warnings and all(f.incomplete for f in c.changes)
    assert c.changes[1].status == "removed" and len(parse(g, c)[0].warnings) == 3
    assert git_provider(g).read("d/f.py", c.head) == "code"
    assert calls[-1][1].endswith("/projects/group%2Fsub%2Frepo/repository/files/d%2Ff.py/raw")
    assert calls[-1][2]["params"] == {"ref": "h"}


def test_local(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True).stdout

    git("init", "-q")
    path = tmp_path / "a b.py"
    path.write_bytes(b"a=1\n")
    git("add", "--", "a b.py")
    path.write_bytes(b"a=2\n")
    g = GitConfig(provider="local", local_path=str(tmp_path))
    monkeypatch.delenv("DEVTOOLS_GIT_ROOTS", raising=False)
    with pytest.raises(PermissionDenied):
        git_provider(g)
    monkeypatch.setenv("DEVTOOLS_GIT_ROOTS", str(tmp_path))
    before = git("diff")
    p = git_provider(g)
    c = p.load(0, "", "", "unstaged")
    assert p.read(path.name, c.head).strip() == "a=2"
    assert c.changes[0].path == path.name and before == git("diff")
    with pytest.raises(ValueError):
        p.read("../other", c.head)
    path.write_bytes(b"a=3\n")
    assert c.head != p.load(0, "", "", "unstaged").head
    with pytest.raises(ValueError):
        p.read(path.name, c.head)


def test_auto_fallback(http):
    replies, calls = http
    replies.extend(
        [
            httpx.Response(429),
            httpx.Response(400),
            httpx.Response(422),
            {"choices": [{"message": {"content": '{"findings":[]}'}}]},
        ]
    )
    out, m = llm_provider(LLMConfig(provider="jan", model="m")).review("s", "test")
    assert not out.findings and m.input_tokens is None and m.mode == "prompt_only"
    assert [x[2]["json"].get("response_format", {}).get("type") for x in calls] == [
        "json_schema",
        "json_schema",
        "json_object",
        None,
    ]


def test_ollama(http):
    replies, calls = http
    replies.extend(
        [
            {"models": [{"name": "local"}]},
            {"message": {"content": '{"findings":[]}'}, "eval_count": 5},
        ]
    )
    p = llm_provider(LLMConfig(provider="ollama", model="local"))
    assert p.models() == ["local"]
    assert p.review("s", "x")[1].output_tokens == 5
    assert calls[-1][1].endswith("/api/chat")


@pytest.mark.parametrize(
    "reply,expected",
    [
        (httpx.Response(401), AuthenticationError),
        (httpx.Response(429), RateLimit),
        (httpx.ReadTimeout("timeout"), NetworkTimeout),
        ({"choices": [{"message": {"content": "bad"}}]}, InvalidResponse),
    ],
)
def test_errors(http, reply, expected):
    http[0].append(reply)
    with pytest.raises(expected):
        llm_provider(LLMConfig(provider="jan", model="x", max_retries=0)).review("a", "b")


def test_credentials(monkeypatch, http):
    monkeypatch.setenv("MY_API_KEY", "sensitive-value")
    c = LLMConfig(provider="openai", api_key_env_var="MY_API_KEY", model="m")
    monkeypatch.setenv("DEVTOOLS_LLM_URLS", "https://api.openai.com/v1")
    monkeypatch.delenv("DEVTOOLS_ALLOW_REMOTE_LLM", raising=False)
    with pytest.raises(PermissionDenied):
        llm_provider(c)
    monkeypatch.setenv("DEVTOOLS_ALLOW_REMOTE_LLM", "1")
    with pytest.raises(ValueError):
        llm_provider(c)
    monkeypatch.setenv("DEVTOOLS_URL_MY_API_KEY", "https://api.openai.com/v1")
    http[0].append({"data": [{"id": "m"}]})
    assert llm_provider(c).models() == ["m"]
    assert "sensitive-value" not in c.model_dump_json()
    assert http[1][0][2]["headers"]["Authorization"] == "Bearer sensitive-value"


def test_openai_live_preset(http, monkeypatch):
    from examples.workflows import graph

    api, ui = graph("github_openai")
    assert api["1"]["inputs"]["repository"] == "damirazo/devtools-orders-demo"
    assert api["1"]["inputs"]["provider"] == "github"
    assert not api["1"]["inputs"]["token_env_var"]
    assert api["2"]["inputs"]["number"] == 1
    assert api["9"]["inputs"]["preset"] == "requirements"
    config = LLMConfig(**api["5"]["inputs"])
    base = "https://api.openai.com/v1"
    monkeypatch.setenv("DEVTOOLS_LLM_URLS", base)
    monkeypatch.setenv("DEVTOOLS_ALLOW_REMOTE_LLM", "1")
    monkeypatch.setenv("DEVTOOLS_URL_DEVTOOLS_OPENAI_API_KEY", base)
    monkeypatch.setenv("DEVTOOLS_OPENAI_API_KEY", "demo-test-value")
    http[0].append({"choices": [{"message": {"content": '{"findings":[]}'}}]})
    llm_provider(config).review("requirements", "test")
    _, url, opts = http[1][0]
    assert url == base + "/chat/completions"
    body = opts["json"]
    assert body["model"] == "gpt-5.4-mini"
    assert body["response_format"]["type"] == "json_schema"
    assert "temperature" not in body and "seed" not in body
    assert "demo-test-value" not in str((api, ui, body))


def test_demo_launcher(monkeypatch):
    from examples import launch_openai as launcher

    monkeypatch.delenv("DEVTOOLS_ALLOW_REMOTE_LLM", raising=False)
    env = launcher.configure("mock-openai-key")
    assert env["DEVTOOLS_URL_DEVTOOLS_OPENAI_API_KEY"] == env["DEVTOOLS_LLM_URLS"] == launcher.BASE
    assert env["DEVTOOLS_ALLOW_REMOTE_LLM"] == "1"
    with pytest.raises(PermissionDenied):
        llm_provider(LLMConfig(provider="openai", model="m"))

    def get(url, **kwargs):
        assert url == "https://api.openai.com/v1/models/gpt-5.4-mini"
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return httpx.Response(401, text="mock-openai-key")

    monkeypatch.setattr(httpx, "get", get)
    with pytest.raises(SystemExit, match="HTTP 401") as exc:
        launcher.check(env[launcher.KEY])
    assert "mock-openai-key" not in str(exc.value)


@pytest.mark.parametrize(
    "code", ["insufficient_quota", "project_spend_limit_exceeded", "credit_balance_exhausted"]
)
def test_no_retry_or_response_leak_for_quota(http, code):
    replies, calls = http
    replies.append(
        httpx.Response(429, json={"error": {"code": code, "message": "private details"}})
    )
    with pytest.raises(RateLimit, match=code) as exc:
        llm_provider(LLMConfig(provider="jan", model="x", max_retries=2)).review("a", "b")
    assert len(calls) == 1 and "private details" not in str(exc.value)


def test_transient_limit_retries(http):
    replies, calls = http
    replies.extend(
        [
            httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}),
            {"choices": [{"message": {"content": '{"findings":[]}'}}]},
        ]
    )
    llm_provider(LLMConfig(provider="jan", model="x", max_retries=1)).review("a", "b")
    assert len(calls) == 2
