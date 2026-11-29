"""`deploy.keep_newer` — the dispatcher never puts the live host back (29.11).

ai-battles, 29.11 16:19–16:25 UTC: the operator pushed a hotfix to the product's origin and deployed it by hand. The
dispatcher's clone did not have that commit. Six minutes later the batch timer took the clone's head — an ANCESTOR of what
was live — force-pushed it to the game host and deployed it: the fix was gone from the site.

Real git on three repositories: the product's origin, the dispatcher's clone, the game host's bare repository. The
«ssh host» is a prefix the stand-in runner strips; the deploy script is a stand-in that answers as the real one does."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from team import config as C, gitops, servicedeploy

from test_parallel_lanes import _settings

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"}
HOST = "gamehost"


def _git(cwd: Path, *args: str) -> str:
    cp = subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0, f"git {' '.join(args)}: {cp.stderr}"
    return cp.stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / f"{name}.txt").write_text(name + "\n", encoding="utf-8")
    _git(repo, "add", "-A"); _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


class World:
    def __init__(self, tmp_path: Path, keep_newer: bool):
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.origin, self.hostrepo, self.operator = tmp_path / "origin.git", tmp_path / "host.git", tmp_path / "operator"
        for bare in (self.origin, self.hostrepo):
            _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
        st = _settings(tmp_path)
        d = st.products_dir / "fleets"
        d.mkdir(parents=True, exist_ok=True)
        raw = {**C.PRODUCT_DEFAULTS, "slug": "fleets", "name": "fleets", "host": "fleets.example",
               "repo": {"url": str(self.origin), "branch": "main", "kind": "service"},
               "deploy": {"mode": "service", "host": HOST, "origin": str(self.hostrepo), "batch": True, "keep_newer": keep_newer}}
        self.p = C.Product("fleets", d, raw, st)
        self.clone = self.p.repo_dir
        self.clone.parent.mkdir(parents=True, exist_ok=True)
        _git(tmp_path, "clone", "-q", str(self.origin), str(self.clone))
        _git(self.clone, "checkout", "-q", "-B", "main")
        self.a = _commit(self.clone, "a")
        _git(self.clone, "push", "-q", "origin", "main")
        _git(self.clone, "push", "-q", str(self.hostrepo), "main:refs/heads/main")
        self.deployed: list[str] = []

    def runner(self, cmd, **kw):
        """git for real, with the «ssh host» prefix taken off; anything else is the deploy script of the game host."""
        cmd = [str(c) for c in cmd]
        if cmd[0] == "git":
            real = [c[len(HOST) + 1:] if c.startswith(HOST + ":") else c for c in cmd]
            return subprocess.run(real, capture_output=True, text=True, timeout=60, env=ENV)
        words = " ".join(cmd).split()                                   # over ssh the script and its arguments are one string
        sha = words[words.index("--sha") + 1] if "--sha" in words else ""
        self.deployed.append(sha)
        return subprocess.CompletedProcess(cmd, 0, f"== deployed slug=fleets sha={sha} colour=blue port=4001 url=https://fleets.example\n", "")

    def live(self) -> str:
        return _git(self.hostrepo, "rev-parse", "refs/heads/main")

    def merged_task(self) -> str:
        """A task merged by the dispatcher: a commit in the clone, pushed to the product's origin."""
        sha = _commit(self.clone, f"task-{len(self.deployed)}-{os.urandom(2).hex()}")
        _git(self.clone, "push", "-q", "origin", "main")
        return sha

    def operator_hotfix(self) -> str:
        """The operator: a clone of his own, a commit on top of origin, pushed to origin and deployed to the game host."""
        if not self.operator.exists():
            _git(self.operator.parent, "clone", "-q", str(self.origin), str(self.operator))
        _git(self.operator, "pull", "-q", "--ff-only", "origin", "main")
        sha = _commit(self.operator, "hotfix-privacy-line")
        _git(self.operator, "push", "-q", "origin", "main")
        _git(self.operator, "push", "-q", "--force", str(self.hostrepo), "main:refs/heads/main")
        return sha


def test_without_the_switch_the_batch_puts_the_live_host_back(tmp_path: Path):
    """The defect as it happened: known, and kept while the switch is off."""
    w = World(tmp_path, keep_newer=False)
    merged = w.merged_task()
    hotfix = w.operator_hotfix()
    assert w.live() == hotfix
    res = servicedeploy.run(w.p, sha=merged, runner=w.runner)
    assert res.ok and w.live() == merged and w.deployed == [merged]        # the fix is gone from the host


def test_with_the_switch_a_commit_the_live_one_contains_is_not_deployed(tmp_path: Path):
    w = World(tmp_path, keep_newer=True)
    merged = w.merged_task()
    hotfix = w.operator_hotfix()
    res = servicedeploy.run(w.p, sha=merged, runner=w.runner, log_path=tmp_path / "deploy.log")
    assert w.live() == hotfix and w.deployed == []                          # nothing pushed, nothing deployed
    assert res.skipped and res.sha == hotfix and "already contains" in res.error
    assert "already contains" in (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert servicedeploy.live_commit(w.p, w.runner) == hotfix


def test_the_clone_takes_the_operators_commit_and_the_batch_deploys_it(tmp_path: Path):
    """What the batch does with the switch on: origin first, then the head — which now IS the hotfix, with the tasks in it."""
    w = World(tmp_path, keep_newer=True)
    w.merged_task()
    hotfix = w.operator_hotfix()
    assert gitops.take_origin(w.clone, "main") == hotfix == gitops.head(w.clone)
    res = servicedeploy.run(w.p, sha=hotfix, runner=w.runner)
    assert res.ok and w.live() == hotfix                                    # the same commit: deployed as asked, nothing moved back
    later = w.merged_task()
    res = servicedeploy.run(w.p, sha=later, runner=w.runner)
    assert res.ok and w.live() == later and w.deployed[-1] == later          # the usual case: ahead of the live one, a plain push
    assert "--force" not in servicedeploy.push_command(w.p, sha=later, force=False)


def test_a_commit_aside_of_the_live_one_does_not_touch_the_host(tmp_path: Path):
    w = World(tmp_path, keep_newer=True)
    hotfix = w.operator_hotfix()                                            # on origin and on the host; the clone is still on A
    aside = _commit(w.clone, "merged-without-the-hotfix")                   # the clone moved on from A by itself
    res = servicedeploy.run(w.p, sha=aside, runner=w.runner)
    assert not res.ok and res.exit_code == servicedeploy.EXIT_LIVE_NOT_BEHIND and "does not contain" in res.error
    assert w.live() == hotfix and w.deployed == []
    # the clone's base never holds what is not on the product's origin (`park_on_base`): taking origin drops the commit
    # that was never pushed and stands on the hotfix — the next deploy is of what is live or ahead of it
    assert gitops.take_origin(w.clone, "main") == hotfix


def test_force_by_hand_is_still_the_operators_word_and_a_host_that_cannot_be_asked_changes_nothing(tmp_path: Path):
    w = World(tmp_path, keep_newer=True)
    merged = w.merged_task()
    w.operator_hotfix()
    res = servicedeploy.run(w.p, sha=merged, force=True, runner=w.runner)
    assert res.ok and w.live() == merged                                    # `team deploy --sha … --force`: as before
    w2 = World(tmp_path / "b", keep_newer=True)
    ahead = w2.merged_task()

    def deaf(cmd, **kw):
        if list(cmd)[:2] == ["git", "ls-remote"]:
            return subprocess.CompletedProcess(cmd, 255, "", "ssh: connect to host gamehost: timed out")
        return w2.runner(cmd, **kw)
    res = servicedeploy.run(w2.p, sha=ahead, runner=deaf)
    assert res.ok and w2.live() == ahead                                    # the host did not answer the question: the plain push decides
    plain = World(tmp_path / "c", keep_newer=False)
    assert plain.p.deploy_keep_newer is False and "--force" in servicedeploy.push_command(plain.p, sha="x")
