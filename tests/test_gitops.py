from __future__ import annotations

from team import gitops
from team.gitops import git


def _repo(tmp_path):
    r = gitops.init_local(tmp_path / "r")
    (r / "a.txt").write_text("a\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "init")
    return r


def test_fresh_task_starts_at_base(tmp_path):
    r = _repo(tmp_path)
    assert gitops.start_task_branch(r, "T-1") == "task/T-1"
    assert git(r, "rev-parse", "HEAD") == git(r, "rev-parse", "main")


def test_retry_keeps_earlier_commit_and_merges_base(tmp_path):
    r = _repo(tmp_path)
    gitops.start_task_branch(r, "T-1")
    (r / "b.txt").write_text("b\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "T-1 attempt")
    git(r, "checkout", "-q", "main")
    (r / "c.txt").write_text("c\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base moved")
    gitops.start_task_branch(r, "T-1")
    log = git(r, "log", "--format=%s")
    assert "T-1 attempt" in log and "base moved" in log


def test_retry_conflict_keeps_earlier_commit(tmp_path):
    r = _repo(tmp_path)
    gitops.start_task_branch(r, "T-1")
    (r / "a.txt").write_text("mine\n")
    git(r, "commit", "-qam", "T-1 attempt")
    attempt = git(r, "rev-parse", "HEAD")
    git(r, "checkout", "-q", "main")
    (r / "a.txt").write_text("theirs\n")
    git(r, "commit", "-qam", "base moved")
    gitops.start_task_branch(r, "T-1")
    assert git(r, "merge-base", "--is-ancestor", attempt, "HEAD", check=False) == ""
    assert "T-1 attempt" in git(r, "log", "--format=%s")
    assert git(r, "merge-base", "--is-ancestor", "main", "HEAD", check=False) == ""
    assert git(r, "status", "--porcelain") == ""


def _remote_setup(tmp_path):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = _repo(tmp_path)
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "-q", "origin", "main")
    return origin, seed


def test_remote_only_task_branch_is_continued(tmp_path):
    origin, seed = _remote_setup(tmp_path)
    gitops.start_task_branch(seed, "T-1")
    (seed / "b.txt").write_text("b\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "T-1 remote attempt")
    git(seed, "push", "-q", "origin", "task/T-1")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    assert git(clone, "rev-parse", "--verify", "-q", "refs/heads/task/T-1", check=False) in ("", None)
    assert gitops.start_task_branch(clone, "T-1") == "task/T-1"
    assert git(clone, "rev-parse", "--abbrev-ref", "HEAD") == "task/T-1"
    assert "T-1 remote attempt" in git(clone, "log", "--format=%s")


def test_remote_without_task_branch_starts_at_base(tmp_path):
    origin, seed = _remote_setup(tmp_path)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    assert gitops.start_task_branch(clone, "T-1") == "task/T-1"
    assert git(clone, "rev-parse", "HEAD") == git(clone, "rev-parse", "origin/main")


def test_open_pull_request_survives_false_502(monkeypatch) -> None:
    """GitHub may answer 5xx to POST /pulls after creating the PR (T-0035, 04.11): the existing PR is found and returned."""
    from team import gitops
    calls = {"get": 0}

    def fake(method, path, body=None):
        if method == "GET":
            calls["get"] += 1
            return [] if calls["get"] == 1 else [{"html_url": "https://github.com/o/r/pull/65"}]
        raise gitops.GitError("github POST: HTTP Error 502")
    monkeypatch.setattr(gitops, "_gh", fake)
    monkeypatch.setattr(gitops.time, "sleep", lambda s: None)
    assert gitops.open_pull_request("https://github.com/o/r.git", "T-1", "main", "t", "b") == "https://github.com/o/r/pull/65"


def test_open_pull_request_real_failure_raises(monkeypatch) -> None:
    import pytest
    from team import gitops

    def fake(method, path, body=None):
        if method == "GET":
            return []
        raise gitops.GitError("github POST: HTTP Error 422")
    monkeypatch.setattr(gitops, "_gh", fake)
    monkeypatch.setattr(gitops.time, "sleep", lambda s: None)
    with pytest.raises(gitops.GitError):
        gitops.open_pull_request("https://github.com/o/r.git", "T-1", "main", "t", "b")


def test_open_pull_request_retries_502_then_201(monkeypatch) -> None:
    from team import gitops
    posts = []

    def fake(method, path, body=None):
        if method == "GET":
            return []
        posts.append(1)
        if len(posts) == 1:
            raise gitops.GitError("github POST: HTTP Error 502")
        return {"html_url": "https://github.com/o/r/pull/7"}
    monkeypatch.setattr(gitops, "_gh", fake)
    monkeypatch.setattr(gitops.time, "sleep", lambda s: None)
    assert gitops.open_pull_request("https://github.com/o/r.git", "T-1", "main", "t", "b").endswith("/pull/7")
    assert len(posts) == 2


def test_open_pull_request_three_502s_raise_transient(monkeypatch) -> None:
    import pytest
    from team import gitops
    posts = []

    def fake(method, path, body=None):
        if method == "GET":
            return []
        posts.append(1)
        raise gitops.GitError("github POST: HTTP Error 502")
    monkeypatch.setattr(gitops, "_gh", fake)
    monkeypatch.setattr(gitops.time, "sleep", lambda s: None)
    with pytest.raises(gitops.GitError) as ei:
        gitops.open_pull_request("https://github.com/o/r.git", "T-1", "main", "t", "b")
    assert len(posts) == 3 and gitops.is_transient(ei.value)


def test_is_transient_matches_git_push_stderr_variants() -> None:
    from team import gitops
    yes = [
        "git push -q origin task/T-1: fatal: unable to access 'https://github.com/o/r.git/': The requested URL returned error: 503",
        "git push: error: RPC failed; HTTP 502 curl 22 The requested URL returned error: 502",
        "git push: remote: Internal Server Error\nremote: ... 503\nfatal: the remote end hung up",
        "git push: fatal: HTTP/2 504 gateway timeout",
        "github POST: HTTP Error 500: Internal Server Error",
        "git push: error: unable to push, status 502",
    ]
    no = [
        "git push: fatal: unable to access 'https://github.com/o/r.git/': The requested URL returned error: 403",
        "git push: remote: Permission to o/r.git denied\nfatal: HTTP 401",
        "github POST: HTTP Error 422: Unprocessable Entity",
        "git push: ! [rejected] task/T-1 -> task/T-1 (stale info)",
        "git push: fatal: HTTP 404 not found",
    ]
    for s in yes:
        assert gitops.is_transient(gitops.GitError(s)), s
    for s in no:
        assert not gitops.is_transient(gitops.GitError(s)), s


def test_push_branch_retries_5xx_but_not_4xx(monkeypatch, tmp_path) -> None:
    import pytest
    from team import gitops
    calls = []

    def mk(msg):
        def fake(repo, *args, **k):
            if args and args[0] == "push":
                calls.append(1)
                raise gitops.GitError(msg)
            return ""
        return fake
    monkeypatch.setattr(gitops, "dirty", lambda r: False)
    monkeypatch.setattr(gitops.time, "sleep", lambda s: None)
    monkeypatch.setattr(gitops, "git", mk("The requested URL returned error: 502"))
    with pytest.raises(gitops.GitError):
        gitops.push_branch(tmp_path, "T-1")
    assert len(calls) == gitops.RETRIES
    calls.clear()
    monkeypatch.setattr(gitops, "git", mk("The requested URL returned error: 403"))
    with pytest.raises(gitops.GitError):
        gitops.push_branch(tmp_path, "T-1")
    assert len(calls) == 1


def _report_conflict(tmp_path):
    """main deletes a fact-check report that the task's branch rewrites (Hit the Line 04.12, T-0454)."""
    r = _repo(tmp_path)
    (r / "d.factcheck.json").write_text('{"by": "hand"}\n')
    git(r, "add", "-A"); git(r, "commit", "-qm", "hand report")
    gitops.start_task_branch(r, "T-1")
    (r / "d.factcheck.json").write_text('{"by": "dispatcher"}\n')
    (r / "d.md").write_text("draft\n")
    git(r, "add", "-A"); git(r, "commit", "-qm", "T-1 draft and report")
    git(r, "checkout", "-q", "main")
    git(r, "rm", "-q", "d.factcheck.json"); git(r, "commit", "-qm", "report removed on main")
    return r


def test_a_conflict_only_in_files_the_branch_owns_is_settled_for_the_branch(tmp_path):
    r = _report_conflict(tmp_path)
    gitops.merge_and_push(r, "T-1", "main", branch_wins=(".factcheck.json",))
    assert git(r, "show", "main:d.factcheck.json") == '{"by": "dispatcher"}' and git(r, "show", "main:d.md") == "draft"


def test_without_branch_wins_the_same_conflict_stops_the_merge(tmp_path):
    import pytest
    r = _report_conflict(tmp_path)
    before = git(r, "rev-parse", "main")
    with pytest.raises(gitops.MergeConflict):
        gitops.merge_and_push(r, "T-1", "main")
    assert git(r, "rev-parse", "main") == before
