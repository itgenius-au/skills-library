#!/usr/bin/env python3
"""Run one review-swarm panel from the orchestrator in a single call (a worktree-bound session).

The orchestrator writes the shared reviewer prompt (SKILL.md, Step 2) to a file first. This
script does the mechanics that restrictive harness guards make slow by hand (no loops or compound
git commands are needed in the session):

  1. makes this run's folder (new-run-dir.sh) and the diff file for the Gemini leg;
  2. makes one detached snapshot per repo-reading leg (snapshots.sh) at the head commit;
  3. builds the GLM packet with the diff inlined (glm_packet.py), or, with --glm-prompt-file, sends
     that file as the complete GLM packet (build it with glm_packet.py; no diff is added);
  4. runs the leg wrappers, each with its own snapshot and a time limit: all at the same time
     on a host with free memory, and in turns (two at a time, or one) on a host that is short
     of memory, so every leg still runs (--max-parallel, default auto);
  5. writes <leg>-report.txt from each output (from the leg's MODEL line on; with no MODEL line, a
     whole report from a clean exit is headed REPORT COMPLETE, NO MODEL LINE, anything else NO MODEL LINE);
  6. runs postpanel.sh into postpanel.txt (only when a repo-reading leg ran: GLM has no snapshot);
  7. on any exit (an error, Ctrl-C or SIGTERM included) stops the legs still running, then
     removes the snapshots.

Usage:
  quick_swarm.py --repo <repo root> --base <sha or ref> --head <sha> --prompt-file <file>
                 --scratch-root <dir> [--glm-prompt-file <file>] [--legs codex,fable,gemini,glm]
                 [--timeout 570] [--fable-effort high] [--max-parallel auto|N]
                 [--budget-file <runbook>] [--budget-kind plan|code|fix-check|confirm|pr-head|other]
                 [--panel-token <hex>]

Review budget: the panel is one round. Before any leg starts it runs `review_budget.py gate` (the runbook
from --budget-file, $REVIEW_BUDGET_FILE, or the one Markdown file this branch added with an "Initial budget:"
line; none found = nothing counted). Budget spent: exit 3 and no leg runs.
It prints `PANEL_TOKEN <hex>`: a later part of the same panel (same --base and --head, same
--scratch-root, for example a split GLM packet) passes `--panel-token <hex>` and is not counted again.

--base takes a SHA or a ref (for example origin/main). The script pins both ends to full SHAs once and
reviews from the merge base of --base and --head, printing a BASE line when that differs from --base.

Exit: 0 the panel ran (read each report: a leg can still be unavailable); 2 usage error or a
setup step failed (no leg ran); 3 the review budget is spent (no leg ran). Env: REVIEW_SKILLS_DIR
overrides the folder that holds the review-with-* skills (tests use it).
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_MAX_BYTES = 60000  # glm_packet.py's limit; GLM silently truncates above it
SKILLS = Path(os.environ.get("REVIEW_SKILLS_DIR") or HERE.parents[1])
SNAPSHOT_LEGS = ("codex", "gemini", "fable")
ALL_LEGS = ("codex", "fable", "gemini", "glm")


MEMINFO = Path(os.environ.get("QUICK_SWARM_MEMINFO") or "/proc/meminfo")  # tests point this at a file
LOW_GB, VERY_LOW_GB = 10.0, 4.0


def host_parallel(n_legs: int, meminfo: Path = MEMINFO) -> tuple[int, str]:
    """How many legs to run at once on this host, and why. Each leg starts a heavy CLI; on a
    memory-starved host launching all four at once can kill them. Short of memory means fewer at
    a time, never fewer legs."""
    try:
        kb = {}
        for line in meminfo.read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemAvailable", "SwapTotal", "SwapFree"):
                kb[key] = int(rest.split()[0])
        avail = kb["MemAvailable"] / 1048576
    except (OSError, KeyError, ValueError, IndexError):
        return n_legs, "host memory not readable: all legs at once"
    swap_full = kb.get("SwapTotal", 0) > 0 and kb.get("SwapFree", 0) < 0.05 * kb["SwapTotal"]
    note = f"{avail:.1f} GB available" + (", swap full" if swap_full else "")
    if avail < VERY_LOW_GB:
        return 1, note
    if avail < LOW_GB or swap_full:
        return min(2, n_legs), note
    return n_legs, note


def fail(msg: str) -> None:
    print(f"quick_swarm: {msg}", file=sys.stderr)
    raise SystemExit(2)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def stop_group(proc: subprocess.Popen) -> None:
    """Stop a leg's whole process group: TERM, then KILL after 10 seconds."""
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, None)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        try:
            proc.wait(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            continue


def run_group(cmd: list[str]) -> subprocess.CompletedProcess:
    """Run a setup step in its own process group; on an error or signal, stop the whole group first."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate()
    except BaseException:
        stop_group(proc)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


NO_MODEL = "NO MODEL LINE: count this leg as unavailable."
COMPLETE_NO_MODEL = "REPORT COMPLETE, NO MODEL LINE: read the out file; the model is unconfirmed."
# Wrapper lines that mean the leg failed. ::FABLE-AUTH:: is NOT one: it only names the auth route of a good run.
FAILURE_MARKER = re.compile(
    r"^::(?:[A-Z]+-(?:TIMEOUT|WEDGED|NOAUTH|MODEL-UNSUPPORTED)|GLM-(?:TRUNCATED|FAILED|EMPTY|PARSE|UNFUNDED|AUTH))::", re.M)
# One line at a time (splitlines, as report_from does), so no pattern spans a line break and none backtracks
# across lines. A label, then at least one letter or digit on the same line; "_" is Markdown, not a word.
REPORT_LINE = re.compile(
    r"^[\W_]*(?:\d+[.)][\W_]*)?(?:Finding\**[ \t]*:(?P<rest>.*)|No (?:findings|issues|defects|problems)[\W_]*$)", re.I)
WORD = re.compile(r"[^\W_]")


def has_report_line(text: str) -> bool:
    for line in text.splitlines():
        m = REPORT_LINE.match(line)
        if not m:
            continue
        rest = m.group("rest")
        if rest is None:
            return True  # a bare "No findings" line
        if not rest.strip().startswith("<one line>") and WORD.search(rest):
            return True
    return False


def complete_report(text: str, rc: int) -> bool:
    """A leg that printed a whole review but no MODEL line: it exited 0, no wrapper failure marker
    stands in the output, and it holds a `Finding:` line with a letter or digit after it on the same
    line, or a bare "No findings" line. A closing note with neither is not a report."""
    return rc == 0 and not FAILURE_MARKER.search(text) and has_report_line(text)


def report_from(text: str, leg: str, rc: int) -> str:
    """The leg's report: from its MODEL line on (Gemini: from the wrapper's model marker)."""
    lines = text.splitlines()
    marker = "::GEMINI-MODEL::" if leg == "gemini" else "MODEL:"
    hits = [i for i, line in enumerate(lines) if line.startswith(marker)]
    if leg == "gemini" and hits and not any(line.strip() for line in lines[hits[0] + 1:]):
        hits = []  # only the wrapper's marker: an empty leg, not a clean one
    if not hits:
        if complete_report(text, rc):
            return f"rc={rc}\n{COMPLETE_NO_MODEL}\n" + "\n".join(lines) + "\n"
        return f"rc={rc}\n{NO_MODEL}\n" + "\n".join(lines[-30:]) + "\n"
    start = hits[0] if leg == "gemini" else hits[-1]
    return f"rc={rc}\n" + "\n".join(lines[start:]) + "\n"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", required=True)
    ap.add_argument("--prompt-file", required=True)
    ap.add_argument("--scratch-root", required=True)
    ap.add_argument("--glm-prompt-file")
    ap.add_argument("--legs", default=",".join(ALL_LEGS))
    ap.add_argument("--timeout", type=int, default=570)
    ap.add_argument("--fable-effort")
    ap.add_argument("--max-parallel", default="auto")
    ap.add_argument("--budget-file")
    ap.add_argument("--budget-kind", default="code", choices=("plan", "code", "fix-check", "confirm", "pr-head", "other"))
    ap.add_argument("--panel-token", help="reuse the round a first call of the same panel counted (its PANEL_TOKEN line)")
    a = ap.parse_args(argv)
    # SIGTERM runs the cleanup below, like Ctrl-C.
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit(143)))

    legs = [leg for leg in a.legs.split(",") if leg]
    bad = [leg for leg in legs if leg not in ALL_LEGS]
    if bad or not legs:
        fail(f"--legs takes codex, fable, gemini, glm: {a.legs}")
    repo = Path(a.repo).resolve()
    prompt = Path(a.prompt_file)
    if not prompt.is_file() or not prompt.read_text().strip():
        fail(f"--prompt-file is missing or empty: {prompt}")
    glm_body = Path(a.glm_prompt_file) if a.glm_prompt_file else prompt
    if a.glm_prompt_file and not glm_body.is_file():
        fail(f"--glm-prompt-file is missing: {glm_body}")
    if a.timeout < 1:
        fail("--timeout must be a positive number of seconds")
    if a.max_parallel != "auto" and not (a.max_parallel.isascii() and a.max_parallel.isdigit() and int(a.max_parallel) >= 1):
        fail(f"--max-parallel takes auto or a number from 1: {a.max_parallel}")
    resolved = []
    for sha in (a.base, a.head):
        rev = run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", f"{sha}^{{commit}}"])
        if rev.returncode:
            fail(f"not a commit in {repo}: {sha}")
        resolved.append(rev.stdout.strip())
    # Pin both ends to full SHAs once, and diff from the merge base: a ref such as origin/main can
    # move during the panel, and a branch cut from an older main would otherwise show main's newer
    # commits as deleted.
    mb = run(["git", "-C", str(repo), "merge-base", resolved[0], resolved[1]])
    if mb.returncode or not mb.stdout.strip():
        fail(f"no merge base of {a.base} and {a.head} in {repo}")
    a.head = resolved[1]
    a.base = mb.stdout.strip()
    if a.base != resolved[0]:
        print(f"BASE {a.base} (the merge base of {resolved[0]} and the head)", flush=True)

    # A later part of the same panel (a split GLM packet, a separate Gemini call) reuses the first part's
    # count: its token file in the scratch root names the same base and head.
    panel_key = f"{a.base} {a.head}\n"
    if a.panel_token:
        tf = Path(a.scratch_root) / f".panel-{a.panel_token}"
        if not (re.fullmatch(r"[0-9a-f]{16}", a.panel_token) and tf.is_file() and tf.read_text() == panel_key):
            fail(f"--panel-token {a.panel_token} is not a panel counted in {a.scratch_root} for {a.base[:12]}..{a.head[:12]}")
        print(f"PANEL_TOKEN {a.panel_token} (round already counted)", flush=True)
    else:
        a.panel_token = None
    # One panel is one review round: count it before anything starts, and refuse once the budget is spent.
    gate = None if a.panel_token else run([sys.executable, str(HERE / "review_budget.py"), "gate", "--repo", str(repo), "--base", a.base,
                "--kind", a.budget_kind, "--label", f"quick_swarm {a.head[:12]}"]
               + (["--file", a.budget_file] if a.budget_file else []))
    if gate is not None:
        sys.stdout.write(gate.stdout)
        if gate.returncode == 3:
            print(f"quick_swarm: REFUSED, the review budget is spent; no leg ran. {gate.stderr.strip()}", file=sys.stderr)
            return 3
        if gate.returncode:
            fail(f"review_budget.py gate failed (exit {gate.returncode}): {gate.stderr.strip()}")
        a.panel_token = secrets.token_hex(8)
        Path(a.scratch_root).mkdir(parents=True, exist_ok=True)
        (Path(a.scratch_root) / f".panel-{a.panel_token}").write_text(panel_key)
        print(f"PANEL_TOKEN {a.panel_token} (pass --panel-token {a.panel_token} to the other parts of this panel)", flush=True)
    # This round is counted, so make the run folder here instead of through new-run-dir.sh (which would count it again).
    Path(a.scratch_root).mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="swarm-", dir=a.scratch_root)).resolve()
    slug = run_dir.name
    print(f"RUN {run_dir}", flush=True)
    diff = run(["git", "-C", str(repo), "diff", f"{a.base}..{a.head}"])
    if diff.returncode:
        fail(f"git diff failed: {diff.stderr.strip()}")
    (run_dir / "diff.txt").write_text(diff.stdout)
    # report_from() needs a `MODEL:` line; a hand-written prompt often does not ask for one, so legs
    # could otherwise look unavailable. Always add the ask to a per-run copy, never to the caller's file.
    leg_prompt = run_dir / "prompt-with-model.txt"
    leg_prompt.write_text(prompt.read_text() + "\n\nStart your report with one line `MODEL: <the exact model id "
                          "this run used>` (or `MODEL: unknown` if you cannot read it back), then the findings.\n")
    if not a.glm_prompt_file:
        glm_body = leg_prompt  # a caller's complete GLM packet is still sent as is

    snap_legs = [leg for leg in legs if leg in SNAPSHOT_LEGS]
    snapshot = {leg: repo / ".claude" / "worktrees" / f"review-{slug}-{leg}" for leg in snap_legs}
    procs: dict = {}
    queue: list[str] = []
    try:
        if snap_legs:
            made = run_group(["bash", str(HERE / "snapshots.sh"), str(repo), slug, a.head, str(run_dir), *snap_legs])
            (run_dir / "snapshots.txt").write_text(made.stdout + made.stderr)
            if made.returncode:
                fail(f"snapshots.sh failed (see {run_dir / 'snapshots.txt'})")
        unavailable: dict[str, str] = {}
        if "glm" in legs:
            if a.glm_prompt_file:
                # A caller's packet is complete: send it as is, no diff added. Same refusals as glm_packet.py,
                # plus one for a packet with no inlined section (the old body-only use of this flag).
                (run_dir / "glm-prompt.txt").unlink(missing_ok=True)
                try:
                    raw = glm_body.read_bytes()
                    if not raw.strip():
                        why = "the prompt body is empty"
                    elif len(raw) > DEFAULT_MAX_BYTES:
                        why = (f"packet is {len(raw)} bytes, over the {DEFAULT_MAX_BYTES} byte limit "
                               "(GLM silently truncates large prompts)")
                    elif not re.search(rb"^=== .+ ===$", raw, re.M):
                        why = ("no inlined file section (a line like `=== path ===`): --glm-prompt-file is the complete "
                               "packet, not a body; build it with glm_packet.py")
                    else:
                        why = ""
                        (run_dir / "glm-prompt.txt").write_bytes(raw)
                except OSError as exc:
                    why = f"cannot read the packet {glm_body}: {exc.strerror or exc}"
                if why:
                    unavailable["glm"] = f"glm_packet.py refused the packet: glm_packet: REFUSED: {why}"
            else:
                packet = run([sys.executable, str(HERE / "glm_packet.py"), "--body", str(glm_body),
                              "--inline", str(run_dir / "diff.txt"), "--out", str(run_dir / "glm-prompt.txt")])
                if packet.returncode:
                    unavailable["glm"] = f"glm_packet.py refused the packet: {packet.stderr.strip()}"
        t = str(a.timeout)
        cmds = {
            "codex": ["bash", str(SKILLS / "review-with-codex" / "codex-exec.sh"), "--mode", "review",
                      "--dir", str(snapshot.get("codex", "")), "--timeout", t, "--prompt-file", str(leg_prompt)],
            "fable": ["bash", str(SKILLS / "review-with-claude" / "fable-exec.sh"), "--dir", str(snapshot.get("fable", "")),
                      "--diff-range", f"{a.base}..{a.head}", "--timeout", t, "--prompt-file", str(leg_prompt)]
                     + (["--effort", a.fable_effort] if a.fable_effort else []),
            "gemini": ["bash", str(SKILLS / "review-with-gemini" / "gemini-exec.sh"), "--dir", str(snapshot.get("gemini", "")),
                       "--timeout", t, "--stdin-file", str(run_dir / "diff.txt"), "--prompt-file", str(prompt)],
            "glm": ["bash", str(SKILLS / "review-with-glm" / "glm-exec.sh"), "--timeout", t, "--retries", "0",
                    "--prompt-file", str(run_dir / "glm-prompt.txt")],
        }
        for leg in legs:
            if leg in unavailable:
                (run_dir / f"{leg}-report.txt").write_text(f"rc=2\nUNAVAILABLE: {unavailable[leg]}\n")
                print(f"LEG {leg} unavailable", flush=True)
        queue = [leg for leg in legs if leg not in unavailable]
        if a.max_parallel == "auto":
            limit, why = host_parallel(len(queue))
        else:
            limit, why = int(a.max_parallel), "set by --max-parallel"
        if queue and limit < len(queue):
            print(f"PARALLEL {limit} of {len(queue)} legs at a time ({why}): every leg still runs, "
                  f"and the panel can take up to {-(-len(queue) // limit)} x {a.timeout} s", flush=True)
        running: list[str] = []
        while queue or running:
            while queue and len(running) < limit:
                leg = queue[0]  # it leaves the queue only once its process is registered
                out = open(run_dir / f"{leg}-out.txt", "w")
                # Own process group, so a stop reaches the wrapper's children too.
                procs[leg] = (subprocess.Popen(cmds[leg], stdout=out, stderr=subprocess.STDOUT, start_new_session=True), out)
                running.append(queue.pop(0))
            done = [leg for leg in running if procs[leg][0].poll() is not None]
            if not done:
                time.sleep(0.2)
                continue
            for leg in done:
                running.remove(leg)
                proc, out = procs[leg]
                rc = proc.returncode
                out.close()
                text = (run_dir / f"{leg}-out.txt").read_text(errors="replace")
                report = report_from(text, leg, rc)
                (run_dir / f"{leg}-report.txt").write_text(report)
                second = report.splitlines()[1]
                state = ("no-model-line" if second == NO_MODEL else
                         "report-model-unconfirmed" if second == COMPLETE_NO_MODEL else "report")
                print(f"LEG {leg} rc={rc} {state} {run_dir / f'{leg}-report.txt'}", flush=True)
        if snap_legs:
            post = run(["bash", str(HERE / "postpanel.sh"), str(repo), slug, str(run_dir), *snap_legs])
            (run_dir / "postpanel.txt").write_text(post.stdout + post.stderr)
            print(f"POSTPANEL rc={post.returncode} {run_dir / 'postpanel.txt'} (1 = REVIEW lines to read)", flush=True)
        else:
            print("POSTPANEL skipped: no repo-reading leg ran, so there is no snapshot to check", flush=True)
    finally:
        # A second signal must not cut the cleanup short.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        for leg, (proc, out) in procs.items():
            if proc.poll() is None:
                stop_group(proc)
                print(f"STOPPED leg {leg}: the run ended before it finished", flush=True)
            out.close()
        for leg in queue:
            print(f"NOT STARTED leg {leg}: the run ended before its turn", flush=True)
        for leg, path in snapshot.items():
            if path.exists():
                gone = run(["git", "-C", str(repo), "worktree", "remove", "--force", str(path)])
                if gone.returncode:
                    print(f"WARN snapshot not removed: {path}: {gone.stderr.strip()}", flush=True)
    print(f"DONE {run_dir}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
