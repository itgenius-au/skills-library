"""Tests for quick_swarm.py: one panel in one call, with fake leg wrappers and a real git repo."""
from __future__ import annotations

import json
import os
import signal
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "quick_swarm.py"

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}

FAKE = """#!/usr/bin/env bash
# Fake {leg} wrapper: record argv as JSON, then print {body}.
python3 -c 'import json,sys; open(sys.argv[1],"a").write(json.dumps(sys.argv[2:])+"\\n")' "{log}" "$@"
{body}
exit {rc}
"""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          env=GIT_ENV, check=True).stdout.strip()


@pytest.fixture()
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, env=GIT_ENV)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True, env=GIT_ENV)
    git(work, "checkout", "-q", "-b", "main")
    git(work, "remote", "add", "origin", str(origin))
    (work / "f.txt").write_text("one\n", encoding="utf-8")
    git(work, "add", "f.txt")
    git(work, "commit", "-q", "-m", "one")
    base = git(work, "rev-parse", "HEAD")
    (work / "f.txt").write_text("two\n", encoding="utf-8")
    git(work, "commit", "-q", "-am", "two")
    head = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", "origin", "main")
    return work, base, head


def fake_skills(tmp_path: Path, bodies: dict[str, tuple[str, int]]) -> tuple[Path, Path]:
    skills = tmp_path / "skills"
    log = tmp_path / "calls.jsonl"
    names = {"codex": ("review-with-codex", "codex-exec.sh"), "fable": ("review-with-claude", "fable-exec.sh"),
             "gemini": ("review-with-gemini", "gemini-exec.sh"), "glm": ("review-with-glm", "glm-exec.sh")}
    for leg, (folder, script) in names.items():
        body, rc = bodies.get(leg, (f"echo 'MODEL: fake-{leg}'; echo '{leg} report body'", 0))
        if leg == "gemini" and leg not in bodies:
            body = "echo '::GEMINI-MODEL:: fake-gemini'; echo 'MODEL: fake-gemini'; echo 'gemini report body'"
        d = skills / folder
        d.mkdir(parents=True)
        (d / script).write_text(FAKE.format(leg=leg, log=log, body=body, rc=rc))
    return skills, log


def run(repo_dir, base, head, tmp_path, skills, *extra, prompt_text="THE ASK: review.\n"):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text(prompt_text)
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    env = {**GIT_ENV, "REVIEW_SKILLS_DIR": str(skills)}
    return subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo_dir), "--base", base, "--head", head,
                           "--prompt-file", str(prompt), "--scratch-root", str(scratch), *extra],
                          capture_output=True, text=True, env=env)


def gone(pid: int, seconds: float = 5.0) -> bool:
    """True once the process has exited. A zombie (state Z, not yet reaped by PID 1) counts as exited."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            state = ""
        if state == "Z":
            return True
        time.sleep(0.1)
    return False


def run_dir_of(result) -> Path:
    line = next(l for l in result.stdout.splitlines() if l.startswith("RUN "))
    return Path(line.split(" ", 1)[1])


def calls(log: Path) -> list[list[str]]:
    return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []


def test_runs_every_leg_and_writes_reports(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills)
    assert result.returncode == 0, result.stderr
    d = run_dir_of(result)
    for leg in ("codex", "fable", "gemini", "glm"):
        report = (d / f"{leg}-report.txt").read_text()
        assert report.startswith("rc=0\n"), report
        assert f"{leg} report body" in report
    assert (d / "gemini-report.txt").read_text().splitlines()[1].startswith("::GEMINI-MODEL::")
    assert "+two" in (d / "diff.txt").read_text()
    assert (d / "postpanel.txt").exists()
    assert "DONE" in result.stdout


def test_each_leg_reads_its_own_snapshot_and_the_range(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills, "--timeout", "300")
    assert result.returncode == 0, result.stderr
    slug = run_dir_of(result).name
    by_leg = {}
    for argv in calls(log):
        for leg in ("codex", "fable", "gemini"):
            if any(f"review-{slug}-{leg}" in a for a in argv):
                by_leg[leg] = argv
        if "--retries" in argv:
            by_leg["glm"] = argv
    assert set(by_leg) == {"codex", "fable", "gemini", "glm"}
    assert by_leg["fable"][by_leg["fable"].index("--diff-range") + 1] == f"{base}..{head}"
    assert by_leg["gemini"][by_leg["gemini"].index("--stdin-file") + 1].endswith("diff.txt")
    assert by_leg["glm"][by_leg["glm"].index("--prompt-file") + 1].endswith("glm-prompt.txt")
    for argv in by_leg.values():
        assert argv[argv.index("--timeout") + 1] == "300"


def test_snapshots_are_removed_even_when_a_leg_fails(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {"codex": ("echo 'crashed'", 7)})
    result = run(work, base, head, tmp_path, skills)
    assert result.returncode == 0, result.stderr
    d = run_dir_of(result)
    assert "NO MODEL LINE" in (d / "codex-report.txt").read_text()
    assert "rc=7" in (d / "codex-report.txt").read_text()
    assert "LEG codex rc=7 no-model-line" in result.stdout
    listing = git(work, "worktree", "list")
    assert "review-" not in listing, listing


def test_a_refused_glm_packet_marks_glm_unavailable(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    # An empty range gives an empty diff; glm_packet refuses an empty inlined file, so GLM is unavailable.
    result = run(work, head, head, tmp_path, skills)
    d = run_dir_of(result)
    assert result.returncode == 0, result.stderr
    assert (d / "glm-report.txt").read_text().startswith("rc=2\nUNAVAILABLE")
    assert not any("--retries" in argv for argv in calls(log))
    assert "review-" not in git(work, "worktree", "list")


def test_only_the_named_legs_run(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills, "--legs", "fable,glm")
    assert result.returncode == 0, result.stderr
    d = run_dir_of(result)
    assert sorted(p.name for p in d.glob("*-report.txt")) == ["fable-report.txt", "glm-report.txt"]
    assert len(calls(log)) == 2


@pytest.mark.parametrize("extra,word", [
    (["--legs", "codex,bard"], "--legs"),
    (["--timeout", "0"], "--timeout"),
])
def test_usage_errors_exit_2_and_run_nothing(repo, tmp_path, extra, word):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills, *extra)
    assert result.returncode == 2
    assert word in result.stderr
    assert calls(log) == []


def test_empty_prompt_and_bad_commit_exit_2(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    assert run(work, base, head, tmp_path, skills, prompt_text="  \n").returncode == 2
    result = run(work, base, "0" * 40, tmp_path, skills)
    assert result.returncode == 2 and "not a commit" in result.stderr
    assert calls(log) == []


def test_a_failed_snapshot_step_exits_2_and_runs_no_leg(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    (work / ".claude").mkdir()
    (work / ".claude" / "worktrees").write_text("a file where the snapshot folder should go\n")
    result = run(work, base, head, tmp_path, skills)
    assert result.returncode == 2, result.stdout
    assert "snapshots.sh failed" in result.stderr
    assert calls(log) == []


def test_glm_only_skips_the_postpanel_check(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills, "--legs", "glm")
    assert result.returncode == 0, result.stderr
    assert "POSTPANEL skipped" in result.stdout
    assert not (run_dir_of(result) / "postpanel.txt").exists()


REPORT = "echo 'Finding: the guard fails open'; echo 'Type: defect'; echo 'Severity: high'; echo 'Evidence: a.py:3'"


@pytest.mark.parametrize("leg,body", [
    ("codex", REPORT),
    ("fable", REPORT),
    ("gemini", REPORT),
    ("glm", REPORT),
    ("codex", "echo 'I read the diff and ran the tests.'; echo 'No findings.'"),
    ("gemini", "echo 'FINDING: shouting label'"),
    ("codex", "echo 'NO ISSUES.'"),
    ("codex", "echo '- **Finding:** > the guard fails open'"),          # list, bold and quote markers before the words
    ("fable", "echo '::FABLE-AUTH:: requested=api-key'; " + REPORT),     # the auth-route line of a good run
    ("fable", "echo '::FABLE-RECOVERED:: from the transcript'; echo '1. **Finding**: a bold, numbered label'"),
])
def test_a_complete_report_with_no_model_line_is_not_a_failed_leg(repo, tmp_path, leg, body):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {leg: (body, 0)})
    result = run(work, base, head, tmp_path, skills, "--legs", leg)
    assert result.returncode == 0, result.stderr
    report = (run_dir_of(result) / f"{leg}-report.txt").read_text()
    lines = report.splitlines()
    assert lines[0] == "rc=0"
    assert lines[1].startswith("REPORT COMPLETE, NO MODEL LINE"), report
    assert "model is unconfirmed" in lines[1]
    assert "unavailable" not in report
    assert "UNAVAILABLE" not in report
    assert "report-model-unconfirmed" in result.stdout
    assert f"LEG {leg} rc=0 no-model-line" not in result.stdout


def test_a_long_complete_report_keeps_every_line(repo, tmp_path):
    work, base, head = repo
    body = "echo 'Finding: first line'; for i in $(seq 1 60); do echo \"detail $i\"; done"
    skills, log = fake_skills(tmp_path, {"codex": (body, 0)})
    result = run(work, base, head, tmp_path, skills, "--legs", "codex")
    report = (run_dir_of(result) / "codex-report.txt").read_text()
    assert "Finding: first line" in report and "detail 60" in report


@pytest.mark.parametrize("body,rc", [
    (REPORT, 7),                                                        # a report-shaped out file, but the leg failed
    (REPORT, 124),                                                      # timed out
    ("echo '::CODEX-TIMEOUT:: killed'; " + REPORT, 0),                 # a wrapper failure marker beats the report words
    ("echo '::GLM-TRUNCATED:: cut off'; echo 'Finding: half a finding'", 0),   # cut off at the token cap, exit 0
    ("echo 'No findings yet; the repository could not be read.'", 0),  # a note that opens with the words
    ("echo 'Finding:'", 0),                                             # a bare label, no finding
    ("echo 'Finding:'; echo 'Hook notice handled; nothing more to add.'", 0),  # empty label, unrelated next line
    ("echo '**Finding:**'", 0),                                         # an empty bold label
    ("echo '- **Finding:** --'; echo 'Closing note.'", 0),              # markers and punctuation, no word
    ("echo '**Finding:** ___'", 0),                                     # underscores are Markdown, not words
    ("printf 'Finding:\\vHook notice handled.\\n'", 0),                  # a vertical tab splits lines too
    ("echo '- Finding: <one line>'", 0),                                # the prompt template echoed back
    ("echo '::FABLE-NOAUTH:: not logged in'; echo 'No findings.'", 0),
    ("echo 'Hook notice handled; nothing more to add.'", 0),           # a closing note, no report
    ("", 0),                                                            # empty
])
def test_no_report_or_a_failed_leg_stays_unavailable(repo, tmp_path, body, rc):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {"codex": (body, rc)})
    result = run(work, base, head, tmp_path, skills, "--legs", "codex")
    assert result.returncode == 0, result.stderr
    report = (run_dir_of(result) / "codex-report.txt").read_text()
    assert report.splitlines()[1] == "NO MODEL LINE: count this leg as unavailable."
    assert f"LEG codex rc={rc} no-model-line" in result.stdout
    assert "report-model-unconfirmed" not in result.stdout


def test_complete_report_is_linear_on_long_whitespace_lines():
    import importlib.util
    spec = importlib.util.spec_from_file_location("quick_swarm_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    n = 3000
    start = time.time()
    for text in (" " * n + "Finding:" + " " * n + "\n", " " * n + "\n", "Finding" + "*" * n + " :" + " " * n, "1." * n):
        assert mod.complete_report(text, 0) is False
    assert time.time() - start < 1.0


def test_a_report_with_a_model_line_is_unchanged(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {"codex": ("echo 'MODEL: fake-codex'; " + REPORT, 0)})
    result = run(work, base, head, tmp_path, skills, "--legs", "codex")
    report = (run_dir_of(result) / "codex-report.txt").read_text()
    assert report.splitlines()[1] == "MODEL: fake-codex"
    assert "LEG codex rc=0 report " in result.stdout


def test_a_gemini_leg_with_only_its_marker_is_not_a_report(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {"gemini": ("echo '::GEMINI-MODEL:: fake-gemini'", 0)})
    result = run(work, base, head, tmp_path, skills, "--legs", "gemini")
    assert result.returncode == 0, result.stderr
    assert "NO MODEL LINE" in (run_dir_of(result) / "gemini-report.txt").read_text()
    assert "LEG gemini rc=0 no-model-line" in result.stdout


def test_sigterm_stops_running_legs_and_removes_snapshots(repo, tmp_path):
    work, base, head = repo
    pid_file = tmp_path / "codex.pid"
    child_file = tmp_path / "child.pid"
    skills, log = fake_skills(tmp_path, {"codex": (f"sleep 60 & echo $! > '{child_file}'; echo $$ > '{pid_file}'; wait", 0)})
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("THE ASK: review.\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    proc = subprocess.Popen([sys.executable, str(SCRIPT), "--repo", str(work), "--base", base, "--head", head,
                             "--prompt-file", str(prompt), "--scratch-root", str(scratch), "--legs", "codex"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**GIT_ENV, "REVIEW_SKILLS_DIR": str(skills)})
    deadline = time.time() + 30
    while not pid_file.exists() and time.time() < deadline:
        time.sleep(0.2)
    assert pid_file.exists(), "the fake leg never started"
    assert "review-" in git(work, "worktree", "list").replace("[main]", "")
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=30)
    assert proc.returncode == 143, (out, err)
    assert "STOPPED leg codex" in out
    for pid in (int(pid_file.read_text()), int(child_file.read_text())):
        assert gone(pid), f"process {pid} is still running"
    listing = git(work, "worktree", "list")
    assert len(listing.splitlines()) == 1, listing


def test_sigterm_during_snapshot_creation_stops_the_whole_step(repo, tmp_path):
    work, base, head = repo
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("quick_swarm.py", "new-run-dir.sh", "glm_packet.py", "postpanel.sh", "review_budget.py"):
        (scripts / name).write_text((SCRIPT.parent / name).read_text())
    pid_file, child_file = tmp_path / "snap.pid", tmp_path / "snap-child.pid"
    (scripts / "snapshots.sh").write_text(
        f"#!/usr/bin/env bash\nsleep 60 & echo $! > '{child_file}'\necho $$ > '{pid_file}'\nwait\n")
    skills, log = fake_skills(tmp_path, {})
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("THE ASK: review.\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    proc = subprocess.Popen([sys.executable, str(scripts / "quick_swarm.py"), "--repo", str(work), "--base", base,
                             "--head", head, "--prompt-file", str(prompt), "--scratch-root", str(scratch)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**GIT_ENV, "REVIEW_SKILLS_DIR": str(skills)})
    deadline = time.time() + 30
    while not (pid_file.exists() and child_file.exists()) and time.time() < deadline:
        time.sleep(0.2)
    assert pid_file.exists() and child_file.exists(), "the fake snapshot step never started"
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=30)
    assert proc.returncode == 143, (out, err)
    for pid in (int(pid_file.read_text()), int(child_file.read_text())):
        assert gone(pid), f"process {pid} from the snapshot step is still running"
    assert calls(log) == []


def _meminfo(tmp_path: Path, avail_gb: float, swap_free_kb: int = 8000000) -> dict:
    f = tmp_path / "meminfo"
    f.write_text(f"MemTotal: 64000000 kB\nMemAvailable: {int(avail_gb * 1048576)} kB\n"
                 f"SwapTotal: 8000000 kB\nSwapFree: {swap_free_kb} kB\n")
    return {"QUICK_SWARM_MEMINFO": str(f)}


def _timed_skills(tmp_path: Path) -> tuple[Path, Path]:
    """Fake legs that each log a start and an end time, so a test can see which ones overlapped."""
    spans = tmp_path / "spans.txt"
    stamp = """python3 -c 'import time,sys; open(sys.argv[1],"a").write(sys.argv[2]+" "+repr(time.time())+chr(10))'"""
    # Python stamps (BSD date has no %N) and a 2-second leg, so a slow runner cannot blur the turns.
    body = (f"{stamp} '{spans}' S; sleep 2; {stamp} '{spans}' E; "
            "echo '::GEMINI-MODEL:: fake'; echo 'MODEL: fake'; echo 'no findings'")
    skills, _ = fake_skills(tmp_path, {leg: (body, 0) for leg in ("codex", "fable", "gemini", "glm")})
    return skills, spans


def _most_at_once(spans: Path) -> int:
    events = sorted((float(line.split()[1]), 1 if line.startswith("S") else -1)
                    for line in spans.read_text().splitlines())
    live = peak = 0
    for _, step in events:
        live += step
        peak = max(peak, live)
    return peak


def _run_env(repo_dir, base, head, tmp_path, skills, env_extra, *extra):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("THE ASK: review.\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo_dir), "--base", base, "--head", head,
                           "--prompt-file", str(prompt), "--scratch-root", str(scratch), *extra],
                          capture_output=True, text=True, env={**GIT_ENV, "REVIEW_SKILLS_DIR": str(skills), **env_extra})


def test_a_host_short_of_memory_runs_all_four_legs_two_at_a_time(repo, tmp_path):
    work, base, head = repo
    skills, spans = _timed_skills(tmp_path)
    result = _run_env(work, base, head, tmp_path, skills, _meminfo(tmp_path, 7.8, swap_free_kb=0))
    assert result.returncode == 0, result.stderr
    assert "PARALLEL 2 of 4 legs at a time (7.8 GB available, swap full)" in result.stdout
    for leg in ("codex", "fable", "gemini", "glm"):
        assert f"LEG {leg} rc=0 report" in result.stdout          # every leg still ran
    assert _most_at_once(spans) <= 2                               # never more than the limit


def test_a_host_very_short_of_memory_runs_the_legs_one_at_a_time(repo, tmp_path):
    work, base, head = repo
    skills, spans = _timed_skills(tmp_path)
    result = _run_env(work, base, head, tmp_path, skills, _meminfo(tmp_path, 2.0))
    assert result.returncode == 0 and result.stdout.count(" rc=0 report") == 4
    assert _most_at_once(spans) == 1                               # one leg ends before the next starts


def test_a_host_with_free_memory_runs_all_legs_at_once(repo, tmp_path):
    work, base, head = repo
    skills, spans = _timed_skills(tmp_path)
    result = _run_env(work, base, head, tmp_path, skills, _meminfo(tmp_path, 40.0))
    assert result.returncode == 0 and "PARALLEL" not in result.stdout
    assert _most_at_once(spans) > 2                                # the control: overlap is detected


def test_max_parallel_overrides_the_host_check(repo, tmp_path):
    work, base, head = repo
    skills, spans = _timed_skills(tmp_path)
    result = _run_env(work, base, head, tmp_path, skills, _meminfo(tmp_path, 40.0), "--max-parallel", "1")
    assert "PARALLEL 1 of 4 legs at a time (set by --max-parallel)" in result.stdout
    assert _most_at_once(spans) == 1                               # one leg ends before the next starts


def test_a_bad_max_parallel_is_a_usage_error(repo, tmp_path):
    work, base, head = repo
    skills, _ = fake_skills(tmp_path, {})
    for bad in ("0", "two", "-1"):
        result = _run_env(work, base, head, tmp_path, skills, {}, "--max-parallel", bad)
        assert result.returncode == 2 and "--max-parallel" in result.stderr


def _host_parallel():
    import importlib.util
    spec = importlib.util.spec_from_file_location("quick_swarm", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.host_parallel


def test_host_parallel_rules(tmp_path):
    hp = _host_parallel()

    def info(avail_gb, swap_total=8000000, swap_free=8000000):
        f = tmp_path / "m"
        f.write_text(f"MemAvailable: {int(avail_gb * 1048576)} kB\nSwapTotal: {swap_total} kB\nSwapFree: {swap_free} kB\n")
        return f
    assert hp(4, info(40))[0] == 4                                  # the control: plenty of memory
    assert hp(4, info(7))[0] == 2                                   # low memory, swap not full
    assert hp(4, info(40, swap_free=0))[0] == 2                     # plenty of memory, swap full
    assert hp(4, info(40, swap_total=0, swap_free=0))[0] == 4       # a host with no swap is not "swap full"
    assert hp(4, info(3))[0] == 1
    assert hp(1, info(7))[0] == 1                                   # never above the leg count
    assert hp(4, tmp_path / "missing")[0] == 4                      # macOS: no /proc/meminfo
    bad = tmp_path / "bad"
    bad.write_text("MemAvailable: lots\n")
    assert hp(4, bad)[0] == 4


def test_a_stop_names_the_legs_that_never_started(repo, tmp_path):
    work, base, head = repo
    started = tmp_path / "started"
    skills, _ = fake_skills(tmp_path, {"codex": (f"touch '{started}'; sleep 60", 0), "fable": ("echo 'MODEL: fake'", 0)})
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("THE ASK: review.\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    proc = subprocess.Popen([sys.executable, str(SCRIPT), "--repo", str(work), "--base", base, "--head", head,
                             "--prompt-file", str(prompt), "--scratch-root", str(scratch),
                             "--legs", "codex,fable", "--max-parallel", "1"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**GIT_ENV, "REVIEW_SKILLS_DIR": str(skills)})
    deadline = time.time() + 30
    while not started.exists() and time.time() < deadline:
        time.sleep(0.2)
    assert started.exists()
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode != 0
    assert "STOPPED leg codex" in out and "NOT STARTED leg fable" in out
    assert "LEG fable" not in out                                   # a leg that never ran has no result line
    assert not list((work / ".claude" / "worktrees").glob("review-*"))


def test_glm_prompt_file_is_the_complete_packet_with_no_diff(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    packet = tmp_path / "my-packet.txt"
    packet.write_text("TRIMMED PACKET\n=== f.txt ===\n" + "x" * 41000 + "\n")
    result = run(work, base, head, tmp_path, skills, "--legs", "glm", "--glm-prompt-file", str(packet))
    assert result.returncode == 0, result.stderr
    d = run_dir_of(result)
    assert (d / "glm-prompt.txt").read_text() == packet.read_text()
    assert "+two" not in (d / "glm-prompt.txt").read_text()
    assert (d / "glm-report.txt").read_text().startswith("rc=0\n")


def test_glm_prompt_file_over_the_limit_or_empty_makes_glm_unavailable(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    big = tmp_path / "big.txt"
    big.write_text("y" * 60001)
    result = run(work, base, head, tmp_path, skills, "--legs", "glm", "--glm-prompt-file", str(big))
    assert result.returncode == 0, result.stderr
    report = (run_dir_of(result) / "glm-report.txt").read_text()
    assert report.startswith("rc=2\nUNAVAILABLE") and "60001 bytes" in report
    empty = tmp_path / "empty.txt"
    empty.write_text("  \n")
    result = run(work, base, head, tmp_path, skills, "--legs", "glm", "--glm-prompt-file", str(empty))
    report = (run_dir_of(result) / "glm-report.txt").read_text()
    assert report.startswith("rc=2\nUNAVAILABLE") and "empty" in report
    assert not any("--prompt-file" in argv for argv in calls(log))


def test_glm_prompt_file_with_no_inlined_section_is_refused(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    body_only = tmp_path / "body.txt"
    body_only.write_text("A review body with no code in it.\n")
    result = run(work, base, head, tmp_path, skills, "--legs", "glm", "--glm-prompt-file", str(body_only))
    assert result.returncode == 0, result.stderr
    report = (run_dir_of(result) / "glm-report.txt").read_text()
    assert report.startswith("rc=2\nUNAVAILABLE") and "no inlined file section" in report


def _capture_prompts(tmp_path: Path) -> tuple[Path, Path]:
    """Fake legs that copy the prompt file they were given, so a test sees what a leg received."""
    def body(leg):
        return (f"while [ $# -gt 0 ]; do [ \"$1\" = --prompt-file ] && cp \"$2\" '{tmp_path}/seen-{leg}.txt'; shift; done; "
                f"echo 'MODEL: fake-{leg}'; echo 'body'")
    return fake_skills(tmp_path, {leg: (body(leg), 0) for leg in ("codex", "fable")})


def test_a_prompt_without_a_model_line_gets_the_instruction_for_codex_and_fable(repo, tmp_path):
    work, base, head = repo
    skills, _ = _capture_prompts(tmp_path)
    result = run(work, base, head, tmp_path, skills, "--legs", "codex,fable")
    assert result.returncode == 0, result.stderr
    for leg in ("codex", "fable"):
        seen = (tmp_path / f"seen-{leg}.txt").read_text()
        assert seen.startswith("THE ASK: review.\n")
        assert "MODEL: <the exact model id" in seen


def test_a_prompt_that_only_mentions_model_still_gets_the_instruction(repo, tmp_path):
    work, base, head = repo
    skills, _ = _capture_prompts(tmp_path)
    text = "THE ASK: review the DATA MODEL: tables and columns.\n"
    result = run(work, base, head, tmp_path, skills, "--legs", "codex,fable", prompt_text=text)
    assert result.returncode == 0, result.stderr
    for leg in ("codex", "fable"):
        seen = (tmp_path / f"seen-{leg}.txt").read_text()
        assert seen.startswith(text)
        assert "MODEL: <the exact model id" in seen


def test_the_built_glm_packet_gets_the_instruction(repo, tmp_path):
    work, base, head = repo
    skills, _ = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills, "--legs", "glm")
    assert result.returncode == 0, result.stderr
    assert "MODEL: <the exact model id" in (run_dir_of(result) / "glm-prompt.txt").read_text()


def test_the_callers_prompt_file_is_not_modified(repo, tmp_path):
    work, base, head = repo
    skills, _ = _capture_prompts(tmp_path)
    result = run(work, base, head, tmp_path, skills, "--legs", "codex,fable")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "prompt.txt").read_text() == "THE ASK: review.\n"


# --- the review budget is counted in code, not in prose -----------------------------------------------------

BUDGET = Path(__file__).resolve().parents[1] / "review_budget.py"


def make_runbook(work: Path, budget: int) -> Path:
    rb = work / "docs" / "plans" / "x-runbook.md"
    rb.parent.mkdir(parents=True)
    rb.write_text("# build\n", encoding="utf-8")
    subprocess.run([sys.executable, str(BUDGET), "init", str(rb), "--budget", str(budget)], check=True,
                   capture_output=True)
    return rb


def test_a_panel_counts_one_round_in_the_discovered_runbook(repo, tmp_path):
    work, base, head = repo
    rb = make_runbook(work, 2)
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills)
    assert result.returncode == 0, result.stderr
    assert "ROUND 1 OF 2" in result.stdout
    assert "| 1 |" in rb.read_text(encoding="utf-8") and "quick_swarm" in rb.read_text(encoding="utf-8")


def test_positive_control_a_spent_budget_refuses_and_no_leg_runs(repo, tmp_path):
    work, base, head = repo
    rb = make_runbook(work, 1)
    skills, log = fake_skills(tmp_path, {})
    assert run(work, base, head, tmp_path, skills).returncode == 0  # round 1 of 1
    before = rb.read_text(encoding="utf-8")
    log.unlink()
    result = run(work, base, head, tmp_path, skills)
    assert result.returncode == 3 and "REFUSED" in result.stderr
    assert calls(log) == []  # no leg started
    assert rb.read_text(encoding="utf-8") == before  # and the refused round was not counted


def test_no_runbook_counts_nothing_and_runs_as_before(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills)
    assert result.returncode == 0 and "NO BUDGET RECORD" in result.stdout


def test_an_unreadable_budget_record_fails_closed(repo, tmp_path):
    work, base, head = repo
    bad = tmp_path / "bad.md"
    bad.write_text("# no section\n", encoding="utf-8")
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills, "--budget-file", str(bad))
    assert result.returncode == 2 and calls(log) == []


def test_a_split_panel_reuses_the_first_parts_round_with_its_panel_token(repo, tmp_path):
    work, base, head = repo
    rb = make_runbook(work, 1)
    skills, log = fake_skills(tmp_path, {})
    first = run(work, base, head, tmp_path, skills, "--legs", "glm")
    assert first.returncode == 0, first.stderr
    token = re.search(r"PANEL_TOKEN ([0-9a-f]{16})", first.stdout).group(1)
    second = run(work, base, head, tmp_path, skills, "--legs", "gemini", "--panel-token", token)
    assert second.returncode == 0, second.stderr  # budget of 1 is spent, yet the second part of the panel runs
    assert rb.read_text(encoding="utf-8").count("quick_swarm") == 1  # one round counted for the panel
    third = run(work, base, head, tmp_path, skills, "--legs", "gemini")  # positive control: a new panel refuses
    assert third.returncode == 3 and "REFUSED" in third.stderr


def test_a_panel_token_for_another_range_or_a_made_up_one_is_refused(repo, tmp_path):
    work, base, head = repo
    make_runbook(work, 3)
    skills, log = fake_skills(tmp_path, {})
    first = run(work, base, head, tmp_path, skills, "--legs", "glm")
    token = re.search(r"PANEL_TOKEN ([0-9a-f]{16})", first.stdout).group(1)
    log.unlink(missing_ok=True)
    other = run(work, head, head, tmp_path, skills, "--panel-token", token)
    assert other.returncode == 2 and calls(log) == []
    fake = run(work, base, head, tmp_path, skills, "--panel-token", "0123456789abcdef")
    assert fake.returncode == 2 and calls(log) == []


def test_a_ref_base_is_pinned_to_the_merge_base(repo, tmp_path):
    work, base, head = repo
    # origin/main moves on past the branch point: the review must still diff from the branch point.
    git(work, "checkout", "-q", "-b", "feature", base)
    (work / "g.txt").write_text("feature\n", encoding="utf-8")
    git(work, "add", "g.txt")
    git(work, "commit", "-q", "-m", "feature")
    feature = git(work, "rev-parse", "HEAD")
    git(work, "fetch", "-q", "origin")
    skills, log = fake_skills(tmp_path, {})
    result = run(work, "origin/main", feature[:10], tmp_path, skills, "--legs", "fable")
    assert result.returncode == 0, result.stderr
    assert f"BASE {base}" in result.stdout
    [fable] = calls(log)
    assert fable[fable.index("--diff-range") + 1] == f"{base}..{feature}"


def test_an_ancestor_sha_base_is_used_as_given(repo, tmp_path):
    work, base, head = repo
    skills, log = fake_skills(tmp_path, {})
    result = run(work, base, head, tmp_path, skills, "--legs", "fable")
    assert result.returncode == 0, result.stderr
    assert "BASE " not in result.stdout
