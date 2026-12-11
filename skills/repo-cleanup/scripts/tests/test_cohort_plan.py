#!/usr/bin/env python3
"""Tests for cohort_plan.py. Runs under pytest, or directly: python3 -I test_cohort_plan.py"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cohort_plan.py")
BASE_ENV = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
NOW = "2026-11-26T00:00:00Z"
OLD = "2026-01-01T00:00:00Z"
FRESH = "2026-11-25T00:00:00Z"
GH_STUB = """#!{py}
import json, os, sys
a = sys.argv[1:]
fx = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixture.json")))
pr = a[2]
e = fx.get(pr)
if e is None or e.get("exit"):
    sys.stderr.write("stub gh failure\\n")
    sys.exit(1)
print(json.dumps(e))
"""


def git(repo, *args, date=OLD):
    env = {**BASE_ENV, "GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date}
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


class World:
    """origin (bare) + clone at <root>/proj with branches pushed; main already has 'alpha line'."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.root = os.path.join(tmp, "root")
        self.origin = os.path.join(tmp, "origin.git")
        self.out = os.path.join(tmp, "out")
        os.makedirs(self.root)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True, env=BASE_ENV)
        self.repo = os.path.join(self.root, "proj")
        subprocess.run(["git", "clone", "-q", self.origin, self.repo], check=True, env=BASE_ENV, capture_output=True)
        git(self.repo, "checkout", "-q", "-b", "main")
        self.write("base.txt", "base\n")
        self.commit("base")
        git(self.repo, "push", "-q", "origin", "main")

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "a") as f:
            f.write(text)

    def commit(self, msg, date=OLD):
        git(self.repo, "add", "-A", date=date)
        git(self.repo, "commit", "-q", "-m", msg, date=date)

    def branch(self, name, line, date=OLD):
        """Branch off main with one added line, pushed to origin; back on main afterwards."""
        git(self.repo, "checkout", "-q", "-b", name, "main")
        self.write("work.txt", line + "\n")
        self.commit(name, date=date)
        git(self.repo, "push", "-q", "origin", name)
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "branch", "-q", "-D", name)

    def land_on_main(self, line):
        self.write("work.txt", line + "\n")
        self.commit("land " + line)
        git(self.repo, "push", "-q", "origin", "main")

    def finish(self):
        git(self.repo, "fetch", "-q", "--prune", "origin")
        git(self.repo, "remote", "set-head", "origin", "main")

    def tip(self, branch):
        return git(self.repo, "rev-parse", "refs/remotes/origin/" + branch)

    def cohort(self, rows):
        p = os.path.join(self.tmp, "cohort.tsv")
        with open(p, "w") as f:
            f.write("# comment\n\n" + "".join("\t".join(r) + "\n" for r in rows))
        return p

    def plan(self, repo="proj"):
        p = os.path.join(self.out, repo + ".plan.tsv")
        return open(p).read() if os.path.exists(p) else None


def run_cp(w, cohort_rows, gate="landed", extra=(), env=None, root=None, raw_cohort=None, fetch=False,
           keep_out=False):
    cohort = raw_cohort or w.cohort(cohort_rows)
    if not keep_out:  # --out-dir must be absent or empty at the start of every run
        shutil.rmtree(w.out, ignore_errors=True)
    args = [sys.executable, "-I", SCRIPT, "--root", root or w.root, "--cohort", cohort, "--gate", gate,
            "--out-dir", w.out, *([] if fetch else ["--no-fetch"]), "--now", NOW, *extra]
    p = subprocess.run(args, capture_output=True, text=True, env=env or BASE_ENV)
    rows = {}
    for line in p.stdout.splitlines():
        f = line.split("\t")
        if f[0] in ("OK", "SKIP", "GONE", "ERROR"):
            rows[f[2]] = (f[0], f[3])
    return p.returncode, rows, p.stdout, p.stderr


def with_world(fn):
    def wrapper():
        with tempfile.TemporaryDirectory() as tmp:
            fn(World(tmp), tmp)
    wrapper.__name__ = fn.__name__
    return wrapper


def stub_env(tmp, fixture):
    bindir = os.path.join(tmp, "bin")
    os.makedirs(bindir, exist_ok=True)
    gh = os.path.join(bindir, "gh")
    with open(gh, "w") as f:
        f.write(GH_STUB.format(py=sys.executable))
    os.chmod(gh, os.stat(gh).st_mode | stat.S_IXUSR)
    with open(os.path.join(bindir, "fixture.json"), "w") as f:
        json.dump(fixture, f)
    return {**BASE_ENV, "PATH": bindir + os.pathsep + BASE_ENV["PATH"]}


@with_world
def test_landed_ok_and_positive_control(w, tmp):
    w.branch("landed", "alpha line")
    w.branch("notlanded", "unique never on main")
    w.land_on_main("alpha line")
    w.finish()
    rc, rows, out, _ = run_cp(w, [("proj", "landed"), ("proj", "notlanded")])
    assert rc == 0, out
    assert rows["landed"][0] == "OK" and "age 329d" in rows["landed"][1]
    assert rows["notlanded"][0] == "SKIP" and rows["notlanded"][1].startswith("not landed")
    plan = w.plan()
    assert plan == "landed\t" + w.tip("landed") + "\n"
    assert "notlanded" not in plan
    assert "SUMMARY ok=1 skip=1 gone=0 error=0" in out


@with_world
def test_skips_and_gone(w, tmp):
    for b in ("backup/x", "inuse", "starinuse", "wtbranch"):
        w.branch(b, b + " line")
    w.branch("fresh", "fresh line", date=FRESH)
    w.finish()
    git(w.repo, "worktree", "add", "-q", "-b", "wtbranch", os.path.join(tmp, "wt"), "origin/wtbranch")
    iu1 = os.path.join(tmp, "iu1.tsv")
    open(iu1, "w").write("REPO\tBRANCH\n# c\n\nproj\tinuse\n")
    iu2 = os.path.join(tmp, "iu2.tsv")
    open(iu2, "w").write("*\tstarinuse\n")
    rows_in = [("proj", b) for b in ("nosuch", "backup/x", "inuse", "starinuse", "wtbranch", "fresh")]
    rc, rows, out, _ = run_cp(w, rows_in, extra=["--in-use", iu1, "--in-use", iu2])
    assert rc == 0, out
    assert rows["nosuch"][0] == "GONE"
    assert rows["backup/x"] == ("SKIP", "protected")
    assert rows["inuse"] == ("SKIP", "in use on another machine")
    assert rows["starinuse"] == ("SKIP", "in use on another machine")
    assert rows["wtbranch"] == ("SKIP", "checked out in a worktree here")
    assert rows["fresh"] == ("SKIP", "fresh (1d)")
    assert w.plan() == ""


@with_world
def test_protected_default_and_names(w, tmp):
    w.finish()
    rc, rows, _, _ = run_cp(w, [("proj", "main")])
    assert rows["main"] == ("SKIP", "protected")


def superseded_world(w):
    for b in ("merged", "mismatch", "closed", "boom", "recent"):
        w.branch(b, b + " line")
    w.finish()
    git(w.repo, "remote", "set-url", "origin", "git@github.com:o/r.git")
    t = {b: w.tip(b) for b in ("merged", "mismatch", "closed", "boom", "recent")}

    def pr(n, head, state="MERGED", base="main", upd="2026-01-02T00:00:00Z"):
        return {"headRefOid": head, "baseRefName": base, "state": state, "updatedAt": upd}
    fx = {"1": pr(1, t["merged"]), "2": pr(2, "0" * 40), "3": pr(3, t["closed"], state="CLOSED"),
          "5": pr(5, t["recent"], upd="2026-11-25T12:00:00Z")}
    return fx


@with_world
def test_superseded(w, tmp):
    fx = superseded_world(w)
    env = stub_env(tmp, fx)
    rc, rows, out, _ = run_cp(w, [("proj", "merged", "1"), ("proj", "mismatch", "2"), ("proj", "closed", "3"),
                                  ("proj", "boom", "4"), ("proj", "recent", "5")], gate="superseded", env=env)
    assert rc == 1, out
    assert rows["merged"][0] == "OK" and "verdict" in rows["merged"][1]
    assert rows["mismatch"] == ("SKIP", "gate failed (state=MERGED, base=main, head matches=no)")
    assert rows["closed"] == ("SKIP", "gate failed (state=CLOSED, base=main, head matches=yes)")
    assert rows["boom"][0] == "ERROR"
    assert rows["recent"] == ("SKIP", "fresh (0d)")
    assert w.plan() == "merged\t" + w.tip("merged") + "\n"


@with_world
def test_superseded_bad_origin_url_is_error(w, tmp):
    w.branch("b", "b line")
    w.finish()
    git(w.repo, "remote", "set-url", "origin", "https://example.com/o/r.git")
    env = stub_env(tmp, {"1": {}})
    rc, rows, _, _ = run_cp(w, [("proj", "b", "1")], gate="superseded", env=env)
    assert rc == 1 and rows["b"][0] == "ERROR"
    assert w.plan() == ""


@with_world
def test_usage_errors_write_nothing(w, tmp):
    w.branch("b", "b line")
    w.finish()
    cases = [
        (dict(gate="superseded", cohort_rows=[("proj", "b")]), "missing pr"),
        (dict(cohort_rows=[("nodir", "b")]), "missing repo dir"),
        (dict(cohort_rows=[("proj",)]), "one field"),
        (dict(cohort_rows=[("proj", "")]), "empty field"),
        (dict(cohort_rows=[("proj", "b", "x1")]), "non numeric pr"),
    ]
    for kw, why in cases:
        rc, _, _, _ = run_cp(w, kw.pop("cohort_rows"), **kw)
        assert rc == 2, why
        assert not os.path.exists(w.out) or os.listdir(w.out) == [], why
    # a good row ahead of a bad repo dir must not leave a plan behind
    rc, _, _, _ = run_cp(w, [("proj", "b"), ("nodir", "b")])
    assert rc == 2 and (not os.path.exists(w.out) or os.listdir(w.out) == [])
    rc, _, _, _ = run_cp(w, [("proj", "b")], extra=["--bogus"])
    assert rc == 2


@with_world
def test_plan_empty_when_nothing_passes(w, tmp):
    w.branch("landed", "alpha line")
    w.land_on_main("alpha line")
    w.finish()
    rc, _, _, _ = run_cp(w, [("proj", "landed")])
    assert rc == 0 and w.plan() == "landed\t" + w.tip("landed") + "\n"
    rc, _, _, _ = run_cp(w, [("proj", "nosuch")])
    assert rc == 0 and w.plan() == ""


@with_world
def test_repo_equals_root_basename(w, tmp):
    w.branch("landed", "alpha line")
    w.land_on_main("alpha line")
    w.finish()
    rc, rows, out, _ = run_cp(w, [("proj", "landed")], root=w.repo)
    assert rc == 0 and rows["landed"][0] == "OK", out


@with_world
def test_fetch_failure_and_no_default_are_errors(w, tmp):
    w.branch("landed", "alpha line")
    w.land_on_main("alpha line")
    w.finish()
    # no --no-fetch and a dead origin: every row of the repo is ERROR
    git(w.repo, "remote", "set-url", "origin", os.path.join(tmp, "gone.git"))
    rc, rows, out, _ = run_cp(w, [("proj", "landed")], fetch=True)
    assert rc == 1 and out.startswith("ERROR\tproj\tlanded")
    assert w.plan() == ""
    # default branch unresolvable with --no-fetch
    git(w.repo, "remote", "set-url", "origin", w.origin)
    git(w.repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    rc, rows, _, _ = run_cp(w, [("proj", "landed")])
    assert rc == 1 and rows["landed"][0] == "ERROR"


def load_module():
    spec = importlib.util.spec_from_file_location("cohort_plan_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_inproc(w, rows, gate="landed", patches=None, env_path=None, fetch=False):
    """Call main() in-process so tests can monkeypatch module functions. -> (rc, rows, stdout)."""
    mod = load_module()
    for name, fn in (patches or {}).items():
        setattr(mod, name, fn)
    shutil.rmtree(w.out, ignore_errors=True)
    argv = ["--root", w.root, "--cohort", w.cohort(rows), "--gate", gate, "--out-dir", w.out,
            *([] if fetch else ["--no-fetch"]), "--now", NOW]
    old_path = os.environ["PATH"]
    old_env = {k: os.environ.get(k) for k in BASE_ENV if k.startswith("GIT_")}
    os.environ.update({k: v for k, v in BASE_ENV.items() if k.startswith("GIT_")})
    if env_path:
        os.environ["PATH"] = env_path
    buf, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = mod.main(argv)
    finally:
        os.environ["PATH"] = old_path
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    out = {}
    for line in buf.getvalue().splitlines():
        f = line.split("\t")
        if f[0] in ("OK", "SKIP", "GONE", "ERROR"):
            out[f[2]] = (f[0], f[3])
    return rc, out, buf.getvalue()


def test_classify_requires_a_real_verdict():
    mod = load_module()
    c = mod.classify
    assert c(0, "origin/b: added 1, missing 0, verdict landed") == "landed"
    assert c(1, "origin/b: added 1, missing 1, verdict MISSING") == "missing"
    assert c(1, "origin/b: added 0, missing 0, unverified 1, verdict UNVERIFIED") == "unverified"
    assert c(0, "") is None and c(0, "all fine") is None
    assert c(1, "") is None and c(1, "cannot resolve the base branch") is None
    assert c(2, "origin/b: ERROR x") is None
    assert c(2, "origin/b: added 1, missing 0, verdict landed") is None
    assert c(1, "origin/b: added 1, missing 0, verdict landed") is None


@with_world
def test_no_verdict_is_error_in_both_gates(w, tmp):
    w.branch("b", "b line")
    w.finish()
    git(w.repo, "remote", "set-url", "origin", "git@github.com:o/r.git")
    noverdict = lambda d, default, branch: (1, "", "cannot resolve the base branch")
    rc, rows, out = run_inproc(w, [("proj", "b")], patches={"added_lines": noverdict})
    assert rc == 1 and rows["b"][0] == "ERROR" and "cannot resolve" in rows["b"][1], out
    assert w.plan() == ""
    env = stub_env(tmp, {"1": {"headRefOid": w.tip("b"), "baseRefName": "main", "state": "MERGED",
                               "updatedAt": "2026-01-02T00:00:00Z"}})
    rc, rows, out = run_inproc(w, [("proj", "b", "1")], gate="superseded", patches={"added_lines": noverdict},
                               env_path=env["PATH"])
    assert rc == 1 and rows["b"][0] == "ERROR", out


@with_world
def test_superseded_unverified_skips_and_missing_is_ok(w, tmp):
    w.branch("b", "b line")
    w.finish()
    git(w.repo, "remote", "set-url", "origin", "git@github.com:o/r.git")
    env = stub_env(tmp, {"1": {"headRefOid": w.tip("b"), "baseRefName": "main", "state": "MERGED",
                               "updatedAt": "2026-01-02T00:00:00Z"}})
    unv = lambda d, default, branch: (1, "origin/b: added 0, missing 0, unverified 1, verdict UNVERIFIED", "")
    rc, rows, out = run_inproc(w, [("proj", "b", "1")], gate="superseded", patches={"added_lines": unv},
                               env_path=env["PATH"])
    assert rc == 0 and rows["b"] == ("SKIP", "unverified: no lines to trace"), out
    # real run: b's line is not on main, which is the normal superseded case -> OK with the line shown
    rc, rows, out, _ = run_cp(w, [("proj", "b", "1")], gate="superseded", env=env)
    assert rc == 0 and rows["b"][0] == "OK" and "verdict MISSING" in rows["b"][1], out


@with_world
def test_landed_with_pr_counts_pr_activity(w, tmp):
    w.branch("landed", "alpha line")
    w.land_on_main("alpha line")
    w.finish()
    git(w.repo, "remote", "set-url", "origin", "git@github.com:o/r.git")
    fx = {"1": {"headRefOid": "x", "baseRefName": "main", "state": "MERGED", "updatedAt": "2026-11-25T12:00:00Z"},
          "2": {"headRefOid": "x", "baseRefName": "main", "state": "MERGED", "updatedAt": "2026-01-02T00:00:00Z"},
          "3": {"exit": 1}}
    env = stub_env(tmp, fx)
    rc, rows, out, _ = run_cp(w, [("proj", "landed", "1")], env=env)
    assert rc == 0 and rows["landed"] == ("SKIP", "fresh (0d)"), out
    rc, rows, out, _ = run_cp(w, [("proj", "landed", "2")], env=env)
    assert rc == 0 and rows["landed"][0] == "OK", out
    rc, rows, out, _ = run_cp(w, [("proj", "landed", "3")], env=env)
    assert rc == 1 and rows["landed"][0] == "ERROR", out
    assert w.plan() == ""


@with_world
def test_default_branch_comes_from_the_server(w, tmp):
    w.branch("other", "L line")
    w.branch("feat", "L line")
    w.finish()  # the clone's origin/HEAD now points at main
    subprocess.run(["git", "--git-dir", w.origin, "symbolic-ref", "HEAD", "refs/heads/other"], check=True, env=BASE_ENV)
    assert git(w.repo, "symbolic-ref", "refs/remotes/origin/HEAD") == "refs/remotes/origin/main"
    rc, rows, out, _ = run_cp(w, [("proj", "feat"), ("proj", "main")], fetch=True)
    # "feat" adds a line that "other" (the server default) has, so it is landed only against the server default
    assert rc == 0 and rows["feat"][0] == "OK", out
    assert rows["main"] == ("SKIP", "protected")
    # --no-fetch trusts the stale local alias: against main, feat is not landed
    rc, rows, out, _ = run_cp(w, [("proj", "feat")])
    assert rows["feat"][0] == "SKIP" and rows["feat"][1].startswith("not landed"), out


@with_world
def test_server_default_unresolvable_locally_is_error(w, tmp):
    w.branch("b", "b line")
    w.finish()
    subprocess.run(["git", "--git-dir", w.origin, "symbolic-ref", "HEAD", "refs/heads/ghost"], check=True, env=BASE_ENV)
    rc, rows, out, _ = run_cp(w, [("proj", "b")], fetch=True)
    assert rc == 1 and rows["b"][0] == "ERROR", out
    assert w.plan() == ""


@with_world
def test_subfolder_of_a_repo_is_a_usage_error(w, tmp):
    w.branch("b", "b line")
    w.finish()
    os.makedirs(os.path.join(w.repo, "sub"))
    sub_root = os.path.join(w.repo, "sub")
    # repo "x" resolves to <root>/x, so build a root whose child is a plain subfolder of a repo
    rc, _, _, _ = run_cp(w, [("sub", "b")], root=w.repo)
    assert rc == 2 and not os.path.exists(w.out)
    assert os.path.isdir(sub_root)


@with_world
def test_more_protected_names(w, tmp):
    names = ["HEAD", "main", "master", "staging", "develop", "production", "sync-backup/a", "release/1", "backup/z"]
    for n in names[2:]:  # main exists already; HEAD is covered by its own test
        w.branch(n, n + " line")
    w.finish()
    rc, rows, out, _ = run_cp(w, [("proj", n) for n in names[1:]])
    assert rc == 0, out
    for n in names[1:]:
        assert rows[n] == ("SKIP", "protected"), (n, rows[n])


@with_world
def test_head_is_protected_even_when_it_resolves(w, tmp):
    w.finish()
    # refs/remotes/origin/HEAD exists after set-head, so a "HEAD" row resolves and must be protected
    rc, rows, _, _ = run_cp(w, [("proj", "HEAD")])
    assert rows["HEAD"] == ("SKIP", "protected")


@with_world
def test_duplicate_row_is_usage_error(w, tmp):
    w.branch("b", "b line")
    w.finish()
    rc, _, _, _ = run_cp(w, [("proj", "b"), ("proj", "b")])
    assert rc == 2 and not os.path.exists(w.out)


@with_world
def test_nonempty_out_dir_is_usage_error(w, tmp):
    w.branch("b", "b line")
    w.finish()
    os.makedirs(w.out)
    open(os.path.join(w.out, "proj.plan.tsv"), "w").write("old\tdeadbeef\n")
    rc, _, _, err = run_cp(w, [("proj", "b")], keep_out=True)
    assert rc == 2 and "out-dir" in err
    assert w.plan() == "old\tdeadbeef\n"  # untouched


@with_world
def test_out_dir_that_cannot_be_created_is_usage_error(w, tmp):
    w.branch("b", "b line")
    w.finish()
    blocker = os.path.join(tmp, "blocker")
    open(blocker, "w").write("x")
    w.out = os.path.join(blocker, "sub")  # parent is a file: makedirs fails
    rc, _, _, err = run_cp(w, [("proj", "b")], keep_out=True)
    assert rc == 2 and "Traceback" not in err


@with_world
def test_plan_write_failure_is_exit_1(w, tmp):
    w.branch("landed", "alpha line")
    w.land_on_main("alpha line")
    w.finish()

    def boom(out_dir, repo, items):
        raise OSError("disk full")
    rc, rows, out = run_inproc(w, [("proj", "landed")], patches={"write_plan": boom})
    assert rc == 1 and rows["landed"][0] == "ERROR", out
    assert "OK\t" not in out
    # zero OK rows: still one ERROR for the repo and exit 1
    rc, rows, out = run_inproc(w, [("proj", "nosuch")], patches={"write_plan": boom})
    assert rc == 1 and "ERROR\tproj\t(plan)" in out, out


@with_world
def test_superseded_base_not_default_skips(w, tmp):
    w.branch("b", "b line")
    w.finish()
    git(w.repo, "remote", "set-url", "origin", "git@github.com:o/r.git")
    env = stub_env(tmp, {"1": {"headRefOid": w.tip("b"), "baseRefName": "dev", "state": "MERGED",
                               "updatedAt": "2026-01-02T00:00:00Z"}})
    rc, rows, out, _ = run_cp(w, [("proj", "b", "1")], gate="superseded", env=env)
    assert rows["b"] == ("SKIP", "gate failed (state=MERGED, base=dev, head matches=yes)"), out


@with_world
def test_one_repo_fetch_failure_keeps_the_other_plan(w, tmp):
    w.branch("landed", "alpha line")
    w.land_on_main("alpha line")
    w.finish()
    repo2 = os.path.join(w.root, "proj2")
    subprocess.run(["git", "clone", "-q", w.origin, repo2], check=True, env=BASE_ENV, capture_output=True)
    git(repo2, "fetch", "-q", "origin")
    git(repo2, "remote", "set-url", "origin", os.path.join(tmp, "dead.git"))
    rc, rows, out, _ = run_cp(w, [("proj", "landed"), ("proj2", "landed")], fetch=True)
    lines = out.splitlines()
    assert rc == 1
    assert any(l.startswith("OK\tproj\tlanded") for l in lines)
    assert any(l.startswith("ERROR\tproj2\tlanded") for l in lines)
    assert w.plan("proj") == "landed\t" + w.tip("landed") + "\n"
    assert w.plan("proj2") == ""


@with_world
def test_checkout_during_the_line_check_skips(w, tmp):
    for b in ("a", "b", "c"):
        w.branch(b, b + " line")
        w.land_on_main(b + " line")
    w.finish()
    real = load_module().added_lines

    names = {w.tip(b): b for b in ("a", "b", "c")}

    def checkout_meanwhile(d, default, tip):
        branch = names[tip]
        if branch == "a":  # another session checks out b while a's line check runs
            git(w.repo, "worktree", "add", "-q", "-b", "b", os.path.join(tmp, "wt-b"), "origin/b")
        result = real(d, default, tip)
        if branch == "c":  # ... and checks out c while c's own line check runs
            git(w.repo, "worktree", "add", "-q", "-b", "c", os.path.join(tmp, "wt-c"), "origin/c")
        return result
    rc, rows, out = run_inproc(w, [("proj", "a"), ("proj", "b"), ("proj", "c")],
                               patches={"added_lines": checkout_meanwhile})
    assert rc == 0, out
    assert rows["a"][0] == "OK"
    assert rows["b"] == ("SKIP", "checked out in a worktree here"), out
    assert rows["c"] == ("SKIP", "checked out in a worktree here"), out
    assert w.plan() == "a\t" + w.tip("a") + "\n"


@with_world
def test_local_ref_named_like_the_remote_branch_is_not_checked(w, tmp):
    w.branch("unique", "unique never on main")
    w.finish()
    git(w.repo, "tag", "origin/unique", "main")  # a local tag that shadows origin/unique
    git(w.repo, "branch", "origin/main", "main")  # and a local branch that shadows origin/main
    rc, rows, out, err = run_cp(w, [("proj", "unique")])
    assert rows["unique"][0] == "SKIP" and rows["unique"][1].startswith("not landed"), (out, err)
    assert w.plan() == ""


@with_world
def test_checked_out_branch_tracking_another_name_skips(w, tmp):
    w.branch("feature", "feature line")
    w.land_on_main("feature line")
    w.finish()
    git(w.repo, "worktree", "add", "-q", "-b", "my-feature", os.path.join(tmp, "wt-mf"), "origin/feature")
    git(w.repo, "branch", "-q", "--set-upstream-to=origin/feature", "my-feature")
    rc, rows, out, err = run_cp(w, [("proj", "feature")])
    assert rows["feature"] == ("SKIP", "checked out in a worktree here"), (out, err)
    assert w.plan() == ""


@with_world
def test_token_and_ssh_origin_urls(w, tmp):
    w.branch("merged", "merged line")
    w.finish()
    env = stub_env(tmp, {"1": {"headRefOid": w.tip("merged"), "baseRefName": "main", "state": "MERGED",
                               "updatedAt": "2026-01-02T00:00:00Z"}})
    for url in ("https://x-access-token:SYNTHSECRET@github.com/o/r.git", "ssh://git@github.com/o/r.git"):
        git(w.repo, "remote", "set-url", "origin", url)
        rc, rows, out, err = run_cp(w, [("proj", "merged", "1")], gate="superseded", env=env)
        assert rc == 0 and rows["merged"][0] == "OK", (url, out, err)
    git(w.repo, "remote", "set-url", "origin", "https://x-access-token:SYNTHSECRET@example.com/o/r.git")
    rc, rows, out, err = run_cp(w, [("proj", "merged", "1")], gate="superseded", env=env)
    assert rc == 1 and rows["merged"][0] == "ERROR", out
    assert "SYNTHSECRET" not in out + err


@with_world
def test_error_detail_is_one_masked_line(w, tmp):
    w.branch("b", "b line")
    w.finish()

    def gh_boom(d, pr):
        raise RuntimeError("gh pr view failed: line1\nhttps://u:SYNTHSECRET@github.com/o/r\n<html>body</html>")
    rc, rows, out = run_inproc(w, [("proj", "b", "1")], patches={"gh_pr": gh_boom})
    assert rc == 1 and rows["b"][0] == "ERROR", out
    assert "SYNTHSECRET" not in out and "<html>body</html>" in rows["b"][1], out
    assert sum(1 for l in out.splitlines() if l.startswith("ERROR")) == 1, out


@with_world
def test_long_upstream_error_is_masked_before_truncation(w, tmp):
    w.branch("b", "b line")
    w.finish()
    git(w.repo, "remote", "set-url", "origin", "git@github.com:o/r.git")
    real_run = load_module().run

    def run(args):
        if args[0] == "gh":  # blank lines fold away, so a cut at character 200 lands inside the token
            return 1, "", "x" + "\n " * 60 + "y" * 60 + " https://u:SYNTHSECRET@github.com/o/r\n"
        return real_run(args)
    rc, rows, out = run_inproc(w, [("proj", "b", "1")], patches={"run": run})
    assert rc == 1 and rows["b"][0] == "ERROR", out
    assert "SYNTHSECRET" not in out and "SYNTHSEC" not in out, out


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
