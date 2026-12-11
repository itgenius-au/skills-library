"""Tests for harness-vm.sh, against a fake gcloud on PATH. No test reaches a real cloud."""
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "harness-vm.sh"

FAKE_GCLOUD = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

state = Path(os.environ["FAKE_GCLOUD_DIR"])
args = sys.argv[1:]
with (state / "calls.log").open("a") as f:
    f.write(json.dumps(args) + "\\n")
verb = args[2] if len(args) > 2 else ""
exists = state / "exists"
name = args[3] if len(args) > 3 else ""
not_found = "ERROR: (gcloud.compute.instances) The resource 'projects/p/zones/z/instances/%s' was not found\\n" % name

def flag(name):
    return (state / name).exists()

if verb == "create":
    meta = next(a for a in args if a.startswith("--metadata-from-file="))
    saved = {}
    for pair in meta.split("=", 1)[1].split(","):
        key, path = pair.split("=", 1)
        saved[key] = Path(path).read_text()
    (state / "metadata.json").write_text(json.dumps(saved))
    if flag("create_fails"):
        sys.stderr.write("ERROR: quota exceeded\\n")
        sys.exit(1)
    exists.touch()
    if flag("create_fails_after_creating"):
        sys.stderr.write("ERROR: connection reset\\n")
        sys.exit(1)
elif verb == "get-serial-port-output":
    count = state / "serial_calls"
    n = int(count.read_text()) + 1 if count.exists() else 1
    count.write_text(str(n))
    if flag("preempt_on_first_poll"):
        exists.unlink(missing_ok=True)
    if not exists.exists():
        sys.stderr.write(not_found)
        sys.exit(1)
    if flag("serial_errors_first") and n == 1:
        sys.stderr.write("ERROR: backend error\\n")
        sys.exit(1)
    if flag("serial_always_errors"):
        sys.stderr.write("ERROR: serial access denied\\n")
        sys.exit(1)
    this_poll = state / ("serial.%d" % n)
    if this_poll.exists():
        sys.stdout.write(this_poll.read_text())
        sys.exit(0)
    serial = state / "serial"
    if serial.exists():
        sys.stdout.write(serial.read_text())
elif verb == "describe":
    if flag("describe_errors"):
        sys.stderr.write("ERROR: permission denied\\n")
        sys.exit(1)
    if flag("describe_other_not_found"):
        sys.stderr.write("ERROR: The resource 'projects/p/zones/z' was not found\\n")
        sys.exit(1)
    if not exists.exists():
        sys.stderr.write(not_found)
        sys.exit(1)
    print("harness")
elif verb == "delete":
    if flag("delete_fails"):
        sys.stderr.write("ERROR: delete refused\\n")
        sys.exit(1)
    exists.unlink(missing_ok=True)
else:
    sys.stderr.write("fake gcloud: unknown call %r\\n" % (args,))
    sys.exit(9)
"""

DONE_OK = "boot noise\nstartup-script: PASS one\nstartup-script: PASS one\nstartup-script: DONE pass=1 fail=0\n"
DONE_BAD = (
    "startup-script: PASS one\nstartup-script: FAIL two reason here\nstartup-script: FAIL two reason here\n"
    "startup-script: DONE pass=1 fail=1\n"
)


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "gcloud"
    fake.write_text(FAKE_GCLOUD)
    fake.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    harness = tmp_path / "harness.sh"
    harness.write_text("#!/usr/bin/env bash\necho DONE pass=0 fail=0\n")
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_GCLOUD_DIR=str(state), HOME=str(home),
               HARNESS_VM_POLL_SECONDS="0")
    env.pop("DEV_QUICK_BUILD_CONFIG", None)
    return tmp_path, state, harness, env


def run(box, *args, **kw):
    tmp_path, _, harness, env = box
    out = tmp_path / "serial.txt"
    defaults = ["--project", "my-project", "--harness", str(harness), "--out", str(out), "--minutes", "0"]
    return subprocess.run(["bash", str(SCRIPT), *defaults, *args], env=kw.get("env", env), capture_output=True,
                          text=True, timeout=60)


def calls(box):
    log = box[1] / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def verbs(box):
    return [c[2] for c in calls(box)]


def test_a_clean_run_exits_0_deletes_the_vm_and_confirms_it(box):
    (box[1] / "serial").write_text(DONE_OK)
    r = run(box)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "DONE pass=1 fail=0" in r.stdout
    assert "VM-GONE" in r.stdout
    assert verbs(box)[0] == "create" and "delete" in verbs(box)
    assert verbs(box)[-1] == "describe"
    assert not (box[1] / "exists").exists()
    assert (box[0] / "serial.txt").read_text() == DONE_OK


def test_the_vm_gets_every_safety_flag(box):
    (box[1] / "serial").write_text(DONE_OK)
    assert run(box).returncode == 0
    create = calls(box)[0]
    assert create[:3] == ["compute", "instances", "create"]
    for flag in ("--project=my-project", "--provisioning-model=SPOT", "--max-run-duration=2h",
                 "--instance-termination-action=DELETE", "--no-address", "--no-service-account", "--no-scopes",
                 "--machine-type=e2-standard-4", "--zone=us-central1-a", "--image-family=ubuntu-2404-lts-amd64",
                 "--image-project=ubuntu-os-cloud", "--quiet"):
        assert flag in create


def test_failed_checks_exit_1_print_each_once_and_still_delete(box):
    (box[1] / "serial").write_text(DONE_BAD)
    r = run(box)
    assert r.returncode == 1
    assert r.stdout.count("FAIL two reason here") == 1
    assert "PASS one" not in r.stdout
    assert "delete" in verbs(box)
    assert "VM-GONE" in r.stdout


def test_a_harness_that_never_finishes_exits_3_and_deletes(box):
    (box[1] / "serial").write_text("boot noise\nstartup-script: PASS one\n")
    r = run(box)
    assert r.returncode == 3
    assert "no DONE line" in r.stdout
    assert "delete" in verbs(box)
    assert not (box[1] / "exists").exists()


@pytest.mark.parametrize("text", ["DONE pass=1 fail=0 but not at the end\n", "see DONE pass=x fail=0\n", "UNDONE\n"])
def test_a_line_that_only_looks_like_done_does_not_count(box, text):
    (box[1] / "serial").write_text(text)
    assert run(box).returncode == 3


def test_the_last_done_line_decides(box):
    (box[1] / "serial").write_text("DONE pass=1 fail=0\nDONE pass=1 fail=2\n")
    assert run(box).returncode == 1


def test_a_preempted_vm_exits_3_says_so_and_does_not_delete(box):
    (box[1] / "preempt_on_first_poll").touch()
    r = run(box)
    assert r.returncode == 3
    assert "preempted or self-deleted" in r.stdout
    assert "delete" not in verbs(box)
    assert "VM-GONE" in r.stdout


def test_a_serial_read_error_is_retried_within_the_limit(box):
    (box[1] / "serial").write_text(DONE_OK)
    (box[1] / "serial_errors_first").touch()
    r = run(box, "--minutes", "1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert verbs(box).count("get-serial-port-output") == 2


def test_a_refused_create_exits_2_and_deletes_nothing(box):
    (box[1] / "create_fails").touch()
    r = run(box)
    assert r.returncode == 2
    assert "quota exceeded" in r.stderr
    assert "delete" not in verbs(box)
    assert "get-serial-port-output" not in verbs(box)


def test_a_create_refused_to_an_identity_that_cannot_read_vms_does_not_claim_a_vm(box):
    (box[1] / "create_fails").touch()
    (box[1] / "describe_errors").touch()
    r = run(box)
    assert r.returncode == 4
    assert "the create failed" in r.stderr
    assert "VM-NOT-CONFIRMED-GONE" in r.stdout
    assert "if it exists" in r.stdout
    assert "VM-GONE\n" not in r.stdout


def test_a_create_that_errors_after_creating_still_deletes_the_vm(box):
    (box[1] / "create_fails_after_creating").touch()
    r = run(box)
    assert r.returncode == 2
    assert "delete" in verbs(box)
    assert not (box[1] / "exists").exists()


def test_a_failed_delete_exits_4_and_names_the_vm(box):
    (box[1] / "serial").write_text(DONE_OK)
    (box[1] / "delete_fails").touch()
    r = run(box)
    assert r.returncode == 4
    assert f"VM-NOT-CONFIRMED-GONE {calls(box)[0][3]}" in r.stdout
    assert "2 h" in r.stdout


def test_an_unreadable_vm_state_is_never_read_as_gone(box):
    (box[1] / "serial").write_text(DONE_OK)
    (box[1] / "describe_errors").touch()
    r = run(box)
    assert r.returncode == 4
    assert "delete" in verbs(box)
    assert "VM-GONE" not in r.stdout


def test_a_failed_harness_and_a_left_vm_report_the_vm(box):
    (box[1] / "serial").write_text(DONE_BAD)
    (box[1] / "delete_fails").touch()
    r = run(box)
    assert r.returncode == 4
    assert "FAIL two reason here" in r.stdout


def test_a_signal_during_the_poll_still_deletes_the_vm(box):
    tmp_path, state, harness, env = box
    (state / "serial").write_text("boot noise\n")
    env = dict(env, HARNESS_VM_POLL_SECONDS="30")
    p = subprocess.Popen(["bash", str(SCRIPT), "--project", "p", "--harness", str(harness), "--out",
                          str(tmp_path / "s.txt"), "--minutes", "5"], env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    deadline = time.time() + 20
    while not (state / "serial_calls").exists() and time.time() < deadline:
        time.sleep(0.05)
    assert (state / "serial_calls").exists()
    time.sleep(0.3)
    p.send_signal(signal.SIGTERM)
    out, _ = p.communicate(timeout=20)
    assert p.returncode == 143
    assert "delete" in verbs(box)
    assert not (state / "exists").exists()
    assert "VM-GONE" in out


def test_the_bundle_goes_up_base64_encoded_beside_the_harness(box):
    tmp_path, state, _, _ = box
    (state / "serial").write_text(DONE_OK)
    bundle = tmp_path / "bundle.tgz"
    bundle.write_bytes(b"\x00\x01tarball")
    assert run(box, "--bundle", str(bundle)).returncode == 0
    saved = json.loads((state / "metadata.json").read_text())
    assert "DONE pass=0" in saved["startup-script"]
    assert saved["bundle"].strip() == "AAF0YXJiYWxs"


def test_no_bundle_sends_only_the_startup_script(box):
    (box[1] / "serial").write_text(DONE_OK)
    assert run(box).returncode == 0
    assert list(json.loads((box[1] / "metadata.json").read_text())) == ["startup-script"]


def test_a_path_with_a_comma_cannot_break_the_metadata_flag(box):
    tmp_path, state, harness, _ = box
    (state / "serial").write_text(DONE_OK)
    odd = tmp_path / "odd,name dir"
    odd.mkdir()
    moved = odd / "h,arness.sh"
    shutil.copy(harness, moved)
    r = run(box, "--harness", str(moved))
    assert r.returncode == 0, r.stdout + r.stderr


def test_an_oversize_bundle_is_refused_before_any_cloud_call(box):
    bundle = box[0] / "big.tgz"
    bundle.write_bytes(b"x" * 200_000)  # 266,668 bytes once encoded, over the 256 KiB metadata limit
    r = run(box, "--bundle", str(bundle))
    assert r.returncode == 2
    assert "256" in r.stderr
    assert calls(box) == []


def test_an_oversize_harness_is_refused_before_any_cloud_call(box):
    big = box[0] / "big.sh"
    big.write_text("x" * 262_145)
    r = run(box, "--harness", str(big))
    assert r.returncode == 2
    assert "256" in r.stderr
    assert calls(box) == []


@pytest.mark.parametrize("args, word", [
    (["--harness", "/nope/missing.sh"], "--harness"),
    (["--bundle", "/nope/missing.tgz"], "--bundle"),
    (["--minutes", "abc"], "--minutes"),
    (["--minutes", "111"], "--minutes"),
    (["--minutes", "9" * 20], "--minutes"),
    (["--name", "harness-existing"], "--name"),
    (["--unknown"], "--unknown"),
], ids=["no-harness", "no-bundle", "minutes-text", "minutes-over-vm-limit", "minutes-huge", "name-is-not-an-option", "unknown-flag"])
def test_a_bad_argument_exits_2_before_any_cloud_call(box, args, word):
    r = run(box, *args)
    assert r.returncode == 2
    assert word in r.stderr
    assert calls(box) == []


# The review's cases, each of which failed before the fix.
REAL_PREFIX = "2026-11-03T08:03:01.123456+00:00 harness google_metadata_script_runner[1375]: startup-script: "
KERNEL_PREFIX = "[   33.246321] google_metadata_script_runner[1375]: startup-script: "


@pytest.mark.parametrize("text", [
    "startup-script: expected output: DONE pass=1 fail=0\n",
    "startup-script: FAIL expected DONE pass=1 fail=0\n",
    REAL_PREFIX + "note DONE pass=1 fail=0\n",
], ids=["diagnostic", "fail-line", "prefixed-diagnostic"])
def test_done_text_inside_another_message_is_not_completion(box, text):
    (box[1] / "serial").write_text(text)
    assert run(box).returncode == 3


def test_the_real_serial_format_reads_correctly_and_each_fail_prints_once(box):
    (box[1] / "serial").write_text("".join([
        KERNEL_PREFIX + "FAIL two a reason\r\n", REAL_PREFIX + "FAIL two a reason\n",
        KERNEL_PREFIX + "DONE pass=4 fail=1\r\n", REAL_PREFIX + "DONE pass=4 fail=1\n",
    ]))
    r = run(box)
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.count("FAIL two a reason") == 1
    assert "DONE pass=4 fail=1" in r.stdout


def test_a_prefix_word_inside_a_message_does_not_expose_a_done_line(box):
    (box[1] / "serial").write_text(REAL_PREFIX + "quoting startup-script: DONE pass=1 fail=0\n")
    assert run(box).returncode == 3


def test_an_old_log_in_out_cannot_supply_the_verdict(box):
    tmp_path, state, harness, env = box
    (state / "serial").write_text("boot noise, no result yet\n")
    out = tmp_path / "old.txt"
    out.write_text("DONE pass=1 fail=0\n")
    r = subprocess.run(["bash", str(SCRIPT), "--project", "p", "--harness", str(harness), "--out", str(out),
                        "--minutes", "0"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "old" not in out.read_text() and "DONE" not in out.read_text()


def test_a_read_only_old_log_exits_2_before_any_cloud_call(box):
    tmp_path, state, harness, env = box
    (state / "serial").write_text("boot noise, no result yet\n")
    out = tmp_path / "old.txt"
    out.write_text("DONE pass=1 fail=0\n")
    out.chmod(0o444)
    r = subprocess.run(["bash", str(SCRIPT), "--project", "p", "--harness", str(harness), "--out", str(out),
                        "--minutes", "0"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "--out" in r.stderr
    assert calls(box) == []


def test_an_unwritable_out_exits_2_before_any_cloud_call(box):
    tmp_path, _, harness, env = box
    r = subprocess.run(["bash", str(SCRIPT), "--project", "p", "--harness", str(harness), "--out",
                        str(tmp_path / "no-such-dir" / "s.txt"), "--minutes", "0"], env=env, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 2
    assert "--out" in r.stderr
    assert calls(box) == []


def test_a_harness_that_dies_before_done_still_shows_its_fail_lines(box):
    (box[1] / "serial").write_text("startup-script: FAIL early reason\nstartup-script: PASS one\n")
    r = run(box)
    assert r.returncode == 3
    assert "FAIL early reason" in r.stdout
    assert "no DONE line" in r.stdout


def test_a_serial_read_that_keeps_failing_shows_the_error(box):
    (box[1] / "serial_always_errors").touch()
    r = run(box)
    assert r.returncode == 3
    assert "serial access denied" in r.stdout + r.stderr


def test_a_not_found_about_something_else_is_not_read_as_gone(box):
    (box[1] / "serial").write_text(DONE_OK)
    (box[1] / "describe_other_not_found").touch()
    r = run(box)
    assert r.returncode == 4
    assert "VM-GONE" not in r.stdout
    assert "delete" in verbs(box)


@pytest.mark.parametrize("minutes", ["08", "09"])  # not valid octal: without 10# bash stops on these
def test_zero_padded_minutes_read_as_decimal(box, minutes):
    (box[1] / "serial").write_text(DONE_OK)
    r = run(box, "--minutes", minutes)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "base" not in r.stderr


def test_the_project_comes_from_the_config_when_not_given(box):
    tmp_path, state, harness, env = box
    (state / "serial").write_text(DONE_OK)
    cfg = Path(env["HOME"]) / ".claude"
    cfg.mkdir()
    (cfg / "dev-quick-build.config.json").write_text(json.dumps({"gcp": {"personal_project": "from-config"}}))
    r = subprocess.run(["bash", str(SCRIPT), "--harness", str(harness), "--out", str(tmp_path / "s.txt"), "--minutes",
                        "0"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "--project=from-config" in calls(box)[0]


@pytest.mark.parametrize("value", ["your_gcp_project", "<your_gcp_project>", "   ", None, 123])
def test_a_config_project_that_is_not_set_exits_2_before_any_cloud_call(box, value):
    tmp_path, _, harness, env = box
    cfg = Path(env["HOME"]) / ".claude"
    cfg.mkdir()
    (cfg / "dev-quick-build.config.json").write_text(json.dumps({"gcp": {"personal_project": value}}))
    r = subprocess.run(["bash", str(SCRIPT), "--harness", str(harness), "--out", str(tmp_path / "s.txt"), "--minutes",
                        "0"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "--project" in r.stderr
    assert calls(box) == []


def test_a_fail_line_that_leaves_the_serial_buffer_still_prints_once(box):
    _, state, _, _ = box
    (state / "serial.1").write_text("startup-script: FAIL early reason\n")
    (state / "serial.2").write_text("startup-script: FAIL early reason\nstartup-script: FAIL later reason\n")
    (state / "serial.3").write_text("startup-script: DONE pass=1 fail=2\n")
    r = run(box, "--minutes", "1")
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.count("FAIL early reason") == 1
    assert r.stdout.count("FAIL later reason") == 1


def test_no_project_anywhere_exits_2_before_any_cloud_call(box):
    tmp_path, _, harness, env = box
    r = subprocess.run(["bash", str(SCRIPT), "--harness", str(harness), "--out", str(tmp_path / "s.txt")], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2
    assert "--project" in r.stderr
    assert calls(box) == []


def test_the_default_name_is_unique_and_valid(box):
    (box[1] / "serial").write_text(DONE_OK)
    assert run(box).returncode == 0
    first = calls(box)[0][3]
    (box[1] / "calls.log").unlink()
    assert run(box).returncode == 0
    second = calls(box)[0][3]
    assert first != second
    for name in (first, second):
        # The random part: two runs in one second with one pid (separate containers) must not share a name.
        assert re.fullmatch(r"harness-\d{8}-\d{6}-\d+-[0-9a-f]{8}", name) and len(name) <= 63


def test_the_script_is_executable_and_passes_shellcheck():
    assert SCRIPT.stat().st_mode & stat.S_IXUSR
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck unavailable")
    r = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
