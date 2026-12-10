"""Tests for jobs_unpushed.py. Fixture accounts live under a temp folder, and `gh` is a fake on PATH.

Run them as a normal user: --check refuses to run as root, so those tests skip as root.
"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc (Linux)")

HERE = Path(__file__).resolve().parent
SCRIPT = str(HERE.parent / "jobs_unpushed.py")
SWEEP = str(HERE.parent / "jobs_sweep.py")
OLD = time.time() - 30 * 86400
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="--check refuses to run as root")

_spec = importlib.util.spec_from_file_location("jobs_unpushed", SCRIPT)
unpushed_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(unpushed_mod)
_spec = importlib.util.spec_from_file_location("jobs_sweep", SWEEP)
sweep_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_mod)

FAKE_GH = """#!{python}
import json, os, sys
table = json.load(open(os.environ["FAKE_GH_TABLE"]))
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    sys.exit(table.get("auth_rc", 0))
if args[0] == "api":
    path = args[1].split("/")  # repos/<owner>/<repo>/commits/<sha>/pulls
    key = path[1] + "/" + path[2] + "@" + path[4]
    answer = table.get("pulls", {{}}).get(key, "422")
    if answer == "422":
        sys.stderr.write("gh: No commit found for SHA: " + path[4] + " (HTTP 422)\\n")
        sys.exit(1)
    if answer == "404":
        sys.stderr.write("gh: Not Found (HTTP 404)\\n")
        sys.exit(1)
    if answer == "500":
        sys.stderr.write("gh: Server Error (HTTP 500)\\n")
        sys.exit(1)
    print(json.dumps(answer))
    sys.exit(0)
if args[:2] == ["pr", "list"]:
    slug = args[args.index("-R") + 1]
    branch = args[args.index("--head") + 1]
    print(json.dumps([{{"number": n}} for n in table.get("branch_prs", {{}}).get(slug + "@" + branch, [])]))
    sys.exit(0)
sys.exit(9)
"""


def merged(number):
    return {"number": number, "state": "closed", "merged_at": "2026-11-01T00:00:00Z"}


def unmerged(number, state):
    return {"number": number, "state": state, "merged_at": None}


def git(*args, cwd):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def backdate(path, when=OLD):
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        for child in path.iterdir():
            backdate(child, when)
    os.utime(path, (when, when), follow_symlinks=False)


class Box:
    def __init__(self, root):
        self.root = Path(root)
        self.glob = str(self.root / "home" / "*" / ".claude" / "jobs")
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable))
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        self.table = self.root / "gh-table.json"
        self.calls = self.root / "gh-calls.log"
        self.table.write_text("{}")
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_GH_TABLE": str(self.table), "FAKE_GH_LOG": str(self.calls)}

    def gh_answers(self, **table):
        self.table.write_text(json.dumps(table))

    def gh_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def job(self, job_id):
        job = self.root / "home" / "alice" / ".claude" / "jobs" / job_id
        (job / "tmp").mkdir(parents=True)
        (job / "state.json").write_text(json.dumps({"state": "done", "sessionId": f"sess-{job_id}", "name": f"job {job_id}"}))
        return job

    def clone(self, job, branch=None, dirty=False, github="https://github.com/acme/widgets.git", name="repo"):
        """A clone that tracks the bare remote, with an optional unpushed branch. Returns (repo, head)."""
        repo = job / "tmp" / name
        subprocess.run(["git", "clone", "-q", str(self.remote), str(repo)], check=True, capture_output=True)
        if subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=repo, capture_output=True).returncode:
            (repo / "a.txt").write_text("one")  # the first clone of the shared remote makes main
            git("add", "a.txt", cwd=repo)
            git("commit", "-q", "-m", "one", cwd=repo)
            git("push", "-q", "-u", "origin", "main", cwd=repo)
        head = None
        if branch:
            git("checkout", "-q", "-b", branch, cwd=repo)
            (repo / "b.txt").write_text(branch)
            git("add", "b.txt", cwd=repo)
            git("commit", "-q", "-m", branch, cwd=repo)
            head = git("rev-parse", "HEAD", cwd=repo)
            git("checkout", "-q", "main", cwd=repo)
        if dirty:
            (repo / "a.txt").write_text("changed")
        if github:
            git("remote", "set-url", "origin", github, cwd=repo)
        backdate(job / "tmp")
        return repo, head

    def run_sweep_list(self):
        """The plan `jobs_sweep.py --list` prints, built in this process (no scan of every process)."""
        now = time.time()
        rows = [sweep_mod.judge(job, [], set(), 7, now) for job in sweep_mod.find_jobs(self.glob)]
        path = self.root / "plan.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

    def kept_rows(self):
        plan = self.run_sweep_list()
        result = subprocess.run([sys.executable, "-I", SCRIPT, "--plan", str(plan)], capture_output=True,
                                text=True, env=self.env, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        return [json.loads(line) for line in result.stdout.splitlines()]

    def check(self, rows):
        kept = self.root / "kept.jsonl"
        kept.write_text("".join(json.dumps(r) + "\n" for r in rows))
        heads, jobs = self.root / "heads.txt", self.root / "safe-jobs.txt"
        result = subprocess.run([sys.executable, "-I", SCRIPT, "--check", str(kept), "--heads-out", str(heads),
                                 "--safe-jobs-out", str(jobs)], capture_output=True, text=True, env=self.env, timeout=120)
        return result, heads, jobs


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


# ---------------------------------------------------------------- step 1: list

def test_the_list_names_each_unpushed_head(box):
    job = box.job("aaaa0001")
    repo, head = box.clone(job, branch="feature")
    rows = box.kept_rows()
    assert len(rows) == 1
    row = rows[0]
    assert (row["job"], row["repo"], row["problem"]) == (str(job), str(repo), "unpushed heads")
    assert (row["branch"], row["head"], row["ahead"]) == ("feature", head, 1)
    assert row["remote_url"] == "https://github.com/acme/widgets.git" and row["owner"] == "alice"


def test_a_clone_kept_for_another_reason_is_listed_without_a_head(box):
    job = box.job("aaaa0002")
    box.clone(job, dirty=True)
    (row,) = box.kept_rows()
    assert row["problem"] == "dirty" and "head" not in row


def test_a_job_that_is_not_kept_for_a_repo_is_not_listed(box):
    job = box.job("aaaa0003")
    box.clone(job)  # clean and pushed: it is planned for deletion, not kept
    assert box.kept_rows() == []


def test_the_list_makes_no_network_call_and_writes_nothing(box):
    job = box.job("aaaa0004")
    repo, _ = box.clone(job, branch="feature")
    index = repo / (".git") / "index"
    before = (index.read_bytes(), os.stat(index).st_mtime_ns)
    box.kept_rows()
    assert box.gh_calls() == []
    assert (index.read_bytes(), os.stat(index).st_mtime_ns) == before


def test_two_unpushed_branches_give_two_rows(box):
    job = box.job("aaaa0005")
    repo, _ = box.clone(job, branch="one")
    git("checkout", "-q", "-b", "two", "main", cwd=repo)
    (repo / "c.txt").write_text("c")
    git("add", "c.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    backdate(job / "tmp")
    assert sorted(r["branch"] for r in box.kept_rows()) == ["one", "two"]


# ---------------------------------------------------------------- step 2: check

@NOT_ROOT
def test_check_sorts_heads_into_safe_keep_and_review(box):
    safe = box.job("bbbb0001")
    _, safe_head = box.clone(safe, branch="merged-work")
    openpr = box.job("bbbb0002")
    _, open_head = box.clone(openpr, branch="open-work")
    review = box.job("bbbb0003")
    _, review_head = box.clone(review, branch="squashed-work")
    nopr = box.job("bbbb0004")
    _, nopr_head = box.clone(nopr, branch="no-pr")
    rows = box.kept_rows()
    box.gh_answers(
        pulls={f"acme/widgets@{safe_head}": [merged(7)],
               f"acme/widgets@{open_head}": [unmerged(8, "open")],
               f"acme/widgets@{nopr_head}": []},
        branch_prs={"acme/widgets@squashed-work": [9]})
    result, heads, jobs = box.check(rows)
    assert result.returncode == 0, result.stdout + result.stderr
    assert heads.read_text().split() == [safe_head]
    assert jobs.read_text().split() == [str(safe)]
    out = result.stdout
    assert f"KEEP {openpr}" in out and "PR not merged #8:open" in out
    assert f"REVIEW {review}" in out and "merged PR #9" in out
    assert f"KEEP {nopr}" in out and "no pull request has this commit" in out
    assert "1 SAFE, 1 REVIEW, 2 KEEP" in out
    assert review_head not in heads.read_text()


@NOT_ROOT
def test_a_job_is_safe_only_when_every_head_in_it_is_safe(box):
    job = box.job("bbbb0005")
    repo, first = box.clone(job, branch="one")
    git("checkout", "-q", "-b", "two", "main", cwd=repo)
    (repo / "c.txt").write_text("c")
    git("add", "c.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    second = git("rev-parse", "HEAD", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    backdate(job / "tmp")
    rows = box.kept_rows()
    box.gh_answers(pulls={f"acme/widgets@{first}": [merged(1)]})
    result, heads, jobs = box.check(rows)
    assert result.returncode == 0
    assert heads.read_text().split() == [first] and jobs.read_text() == ""
    box.gh_answers(pulls={f"acme/widgets@{first}": [merged(1)],
                          f"acme/widgets@{second}": [merged(2)]})
    result, heads, jobs = box.check(rows)
    assert sorted(heads.read_text().split()) == sorted([first, second]) and jobs.read_text().split() == [str(job)]


@NOT_ROOT
def test_a_job_with_a_dirty_clone_is_never_safe_even_when_its_heads_are(box):
    job = box.job("bbbb0006")
    repo, head = box.clone(job, branch="merged-work")
    other = job / "tmp" / "other"
    subprocess.run(["git", "clone", "-q", str(box.remote), str(other)], check=True, capture_output=True)
    (other / "a.txt").write_text("changed")
    git("remote", "set-url", "origin", "https://github.com/acme/widgets.git", cwd=other)
    backdate(job / "tmp")
    rows = box.kept_rows()
    assert {r["problem"] for r in rows} == {"unpushed heads", "dirty"}
    box.gh_answers(pulls={f"acme/widgets@{head}": [merged(1)]})
    result, heads, jobs = box.check(rows)
    assert jobs.read_text() == "" and f"KEEP {job}" in result.stdout


@NOT_ROOT
def test_a_remote_that_is_not_github_is_kept(box):
    job = box.job("bbbb0007")
    box.clone(job, branch="work", github="git@example.org:acme/widgets.git")
    result, heads, jobs = box.check(box.kept_rows())
    assert "no github remote" in result.stdout and heads.read_text() == "" and jobs.read_text() == ""
    assert box.gh_calls() == ["auth status"]


@NOT_ROOT
def test_a_github_error_is_kept_not_treated_as_unknown(box):
    job = box.job("bbbb0008")
    _, head = box.clone(job, branch="work")
    rows = box.kept_rows()
    box.gh_answers(pulls={f"acme/widgets@{head}": "500"}, branch_prs={"acme/widgets@work": [3]})
    result, heads, jobs = box.check(rows)
    assert "gh error" in result.stdout and f"REVIEW {job}" not in result.stdout
    assert heads.read_text() == "" and jobs.read_text() == ""


@NOT_ROOT
def test_ssh_style_github_remotes_work(box):
    job = box.job("bbbb0009")
    _, head = box.clone(job, branch="work", github="git@github.com:acme/widgets.git")
    rows = box.kept_rows()
    box.gh_answers(pulls={f"acme/widgets@{head}": [merged(5)]})
    result, heads, jobs = box.check(rows)
    assert heads.read_text().split() == [head]


@NOT_ROOT
def test_check_without_gh_signed_in_writes_nothing(box):
    job = box.job("bbbb0010")
    box.clone(job, branch="work")
    rows = box.kept_rows()
    box.gh_answers(auth_rc=1)
    result, heads, jobs = box.check(rows)
    assert result.returncode == 1 and "gh is not usable" in result.stdout
    assert not heads.exists() and not jobs.exists()


@NOT_ROOT
def test_the_same_head_is_asked_once(box):
    job = box.job("bbbb0011")
    repo, head = box.clone(job, branch="work")
    second = job / "tmp" / "copy"
    subprocess.run(["git", "clone", "-q", str(repo), str(second)], check=True, capture_output=True)
    backdate(job / "tmp")
    rows = box.kept_rows()
    assert rows, "the control: the job is kept for its unpushed head"
    box.gh_answers(pulls={f"acme/widgets@{head}": [merged(1)]})
    box.check(rows + [dict(rows[0], repo=str(second))])
    assert len([c for c in box.gh_calls() if c.startswith("api ")]) == 1


# ---------------------------------------------------------------- usage

def test_check_refuses_to_run_as_root(box, monkeypatch):
    monkeypatch.setattr(unpushed_mod.os, "geteuid", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["jobs_unpushed.py", "--check", "x", "--heads-out", "h", "--safe-jobs-out", "j"])
    assert unpushed_mod.main() == 2
    assert box.gh_calls() == []


def test_usage_errors(box):
    def run(*args):
        return subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True, env=box.env)

    assert run().returncode == 2
    assert run("--plan", "a", "--check", "b").returncode == 2
    assert run("--check", "b").returncode == 2
    assert run("--plan", "a", "--heads-out", "h").returncode == 2
    assert run("--help").returncode == 0


# ---------------------------------------------------------------- the two scripts together

@NOT_ROOT
def test_a_verified_head_lets_the_sweep_clear_the_job(box):
    job = box.job("cccc0001")
    _, head = box.clone(job, branch="merged-work")
    rows = box.kept_rows()
    box.gh_answers(pulls={f"acme/widgets@{head}": [merged(1)]})
    result, heads, jobs = box.check(rows)
    assert result.returncode == 0
    cmd = [sys.executable, "-I", SWEEP, "--execute", "--max-jobs", "5", "--max-gb", "1", "--jobs-glob", box.glob,
           "--log-dir", str(box.root / "logs"), "--only", str(jobs), "--verified-heads", str(heads)]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert list((job / "tmp").iterdir()) == [] and (job / "state.json").exists()
    # Without the heads file the same job stays.
    job2 = box.job("cccc0002")
    box.clone(job2, branch="other-work")
    names = box.root / "only2.txt"
    names.write_text(f"{job2}\n")
    cmd2 = cmd[:cmd.index("--only")] + ["--only", str(names)]
    cmd2[cmd2.index("--log-dir") + 1] = str(box.root / "logs2")  # a manifest name is the second: do not reuse it
    out = subprocess.run(cmd2, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and (job2 / "tmp" / "repo").exists(), out.stdout + out.stderr


# ---------------------------------------------------------------- remotes, refs and verdict details

@pytest.mark.parametrize("url,expected", [
    ("https://github.com/acme/widgets.git", "acme/widgets"),
    ("https://github.com/acme/widgets", "acme/widgets"),
    ("https://github.com/acme/widgets/", "acme/widgets"),
    ("https://token@github.com/acme/widgets.git", "acme/widgets"),
    ("git@github.com:acme/widgets.git", "acme/widgets"),
    ("ssh://git@github.com/acme/widgets.git", "acme/widgets"),
    ("https://notgithub.com/acme/widgets.git", None),
    ("https://example.org/cache/github.com/acme/widgets.git", None),
    ("https://github.com.evil.example/acme/widgets.git", None),
    ("git@gitlab.com:acme/widgets.git", None),
    ("/srv/git/widgets.git", None),
    ("", None),
])
def test_only_a_real_github_remote_gives_a_repository(url, expected):
    assert unpushed_mod.slug(url) == expected


def test_credentials_in_a_remote_url_do_not_reach_the_output(box):
    job = box.job("dddd0001")
    box.clone(job, branch="work", github="https://user:secret-token@github.com/acme/widgets.git")
    (row,) = box.kept_rows()
    assert row["remote_url"] == "https://github.com/acme/widgets.git"
    assert "secret-token" not in json.dumps(row)


def test_the_github_remote_is_used_even_when_it_is_not_called_origin(box):
    job = box.job("dddd0002")
    repo, _ = box.clone(job, branch="work", github=None)
    git("remote", "add", "upstream", "git@github.com:acme/widgets.git", cwd=repo)
    (row,) = box.kept_rows()
    assert unpushed_mod.slug(row["remote_url"]) == "acme/widgets"


def test_a_detached_head_that_is_unpushed_is_listed(box):
    job = box.job("dddd0003")
    repo, _ = box.clone(job)
    git("checkout", "-q", "--detach", cwd=repo)
    (repo / "b.txt").write_text("two")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo)
    backdate(job / "tmp")
    (row,) = box.kept_rows()
    assert (row["branch"], row["head"]) == ("HEAD", head)


def test_a_tag_that_holds_unpushed_work_is_listed(box):
    job = box.job("dddd0004")
    repo, _ = box.clone(job)
    git("checkout", "-q", "--detach", cwd=repo)
    (repo / "b.txt").write_text("two")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    git("tag", "keepsake", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    backdate(job / "tmp")
    (row,) = box.kept_rows()
    assert row["branch"] == "refs/tags/keepsake"


def test_a_clone_that_is_pushed_by_the_time_of_the_list_says_so(box):
    job = box.job("dddd0005")
    repo, _ = box.clone(job)
    plan = box.root / "plan.jsonl"
    plan.write_text(json.dumps({"job": str(job), "action": "keep", "reason": "repo check", "owner": "alice",
                                "name": "n", "repos": [{"repo": str(repo), "problem": "unpushed heads"}]}) + "\n")
    (row,) = list(unpushed_mod.list_kept(str(plan)))
    assert row["problem"] == "unpushed heads gone since the plan" and "head" not in row


def test_a_repo_that_cannot_be_read_is_listed_as_a_failed_check(box):
    job = box.job("dddd0006")
    plan = box.root / "plan.jsonl"
    plan.write_text(json.dumps({"job": str(job), "action": "keep", "reason": "repo check", "owner": "alice",
                                "name": "n", "repos": [{"repo": str(job / "tmp" / "vanished"),
                                                        "problem": "unpushed heads"}]}) + "\n")
    (row,) = list(unpushed_mod.list_kept(str(plan)))
    assert row["problem"].startswith("check failed")


@NOT_ROOT
def test_a_repository_that_gh_cannot_find_is_kept_with_that_reason(box):
    job = box.job("dddd0007")
    _, head = box.clone(job, branch="work")
    rows = box.kept_rows()
    box.gh_answers(pulls={f"acme/widgets@{head}": "404"}, branch_prs={"acme/widgets@work": [3]})
    result, heads, jobs = box.check(rows)
    assert "repo not found or no access" in result.stdout and f"REVIEW {job}" not in result.stdout
    assert heads.read_text() == ""


@NOT_ROOT
def test_a_pull_request_answer_without_a_merge_time_is_not_a_merge(box):
    job = box.job("dddd0008")
    _, head = box.clone(job, branch="work")
    rows = box.kept_rows()
    box.gh_answers(pulls={f"acme/widgets@{head}": [{"number": 4, "state": "closed"}]})
    result, heads, jobs = box.check(rows)
    assert heads.read_text() == "" and "PR not merged #4:closed" in result.stdout


@NOT_ROOT
def test_an_answer_gh_cannot_be_read_is_kept(box):
    job = box.job("dddd0009")
    _, head = box.clone(job, branch="work")
    rows = box.kept_rows()
    box.gh_answers(pulls={f"acme/widgets@{head}": {"not": "a list"}})
    result, heads, jobs = box.check(rows)
    assert "gh answer not understood" in result.stdout and heads.read_text() == ""


def test_the_list_runs_git_as_the_owner_and_refuses_a_root_owned_clone(box, monkeypatch):
    job = box.job("dddd0010")
    repo, _ = box.clone(job, branch="work")
    plan = box.root / "plan.jsonl"
    plan.write_text(json.dumps({"job": str(job), "action": "keep", "reason": "repo check", "owner": "alice",
                                "name": "n", "repos": [{"repo": str(repo), "problem": "unpushed heads"}]}) + "\n")
    monkeypatch.setattr(unpushed_mod.sweep.os, "geteuid", lambda: 0)
    real = os.lstat
    monkeypatch.setattr(unpushed_mod.os, "lstat", lambda p, *a, **k: _as_root(real(p, *a, **k)) if str(p) == str(job / "tmp") else real(p, *a, **k))
    (row,) = list(unpushed_mod.list_kept(str(plan)))
    assert row["problem"].startswith("check failed") and "owned by root" in row["problem"]


def _as_root(result):
    values = list(result)
    values[4] = 0
    return os.stat_result(values)
