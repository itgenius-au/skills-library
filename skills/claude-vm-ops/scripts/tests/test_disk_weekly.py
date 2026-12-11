"""Tests for disk_weekly.sh. `df` is a fake on PATH, and the log lives in a temp folder."""
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = str(Path(__file__).resolve().parents[1] / "disk_weekly.sh")
pytestmark = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("awk") is None, reason="needs bash and awk")

FAKE_DF = """#!/bin/bash
# prints what `df -B1G --output=size,used,avail,pcent /` prints
[ -n "$FAKE_DF_FAIL" ] && exit 1
if [ -n "$FAKE_DF_RAW" ]; then echo "$FAKE_DF_RAW"; exit 0; fi
echo " 1G-blocks  Used Avail Use%"
echo "      ${FAKE_SIZE}G  ${FAKE_USED}G  ${FAKE_AVAIL}G  ${FAKE_PCT}%"
"""


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    df = bin_dir / "df"
    df.write_text(FAKE_DF)
    df.chmod(df.stat().st_mode | stat.S_IXUSR)
    return {"log": tmp_path / "vm-ops" / "disk.log", "bin": bin_dir, "home": tmp_path}


def run(box, *args, size=678, used=466, avail=212, pct=69, **env):
    full = {**os.environ, "PATH": f"{box['bin']}{os.pathsep}{os.environ['PATH']}", "HOME": str(box["home"]),
            "FAKE_SIZE": str(size), "FAKE_USED": str(used), "FAKE_AVAIL": str(avail), "FAKE_PCT": str(pct), **env}
    return subprocess.run(["bash", SCRIPT, *args], capture_output=True, text=True, env=full, timeout=60)


def earlier(box, days, used):
    box["log"].parent.mkdir(parents=True, exist_ok=True)
    box["log"].write_text(f"{int(time.time() - days * 86400)} 2026-11-01 {used} 300 40\n")


def test_first_reading_is_ok_and_is_logged(box):
    result = run(box, str(box["log"]))
    assert result.returncode == 0
    assert result.stdout == "OK Claude VM disk: 69% used, 212 GB free of 678 GB\n"
    (line,) = box["log"].read_text().splitlines()
    assert re.fullmatch(r"\d{10} \d{4}-\d\d-\d\d 466 212 69", line)


def test_the_log_path_defaults_to_the_home_folder(box):
    result = run(box)
    assert result.returncode == 0 and result.stdout.startswith("OK ")
    assert (box["home"] / ".claude" / "vm-ops" / "disk-weekly.log").read_text().count("\n") == 1


def test_a_second_reading_reports_the_growth_rate(box):
    earlier(box, 7, 445)  # 21 GB more in 7 days: 3.0 GB a day, 212 / 3 = 71 days
    result = run(box, str(box["log"]))
    assert result.stdout == ("OK Claude VM disk: 69% used, 212 GB free of 678 GB; "
                             "growth 3.0 GB/day since last check; about 71 days left\n")
    assert len(box["log"].read_text().splitlines()) == 2


def test_alert_when_the_disk_will_fill_within_14_days(box):
    earlier(box, 2, 386)  # 80 GB in 2 days: 40 GB a day, 212 / 40 = 5 days
    result = run(box, str(box["log"]))
    assert result.stdout == ("ALERT Claude VM disk: 69% used, 212 GB free of 678 GB; "
                             "growth 40.0 GB/day since last check; about 5 days left. "
                             "Run the claude-vm-ops disk-full branch.\n")
    assert result.returncode == 0


def test_alert_when_free_space_is_under_100_gb(box):
    result = run(box, str(box["log"]), used=590, avail=88, pct=87)
    assert result.stdout.startswith("ALERT Claude VM disk: 87% used, 88 GB free of 678 GB")
    assert result.stdout.endswith("Run the claude-vm-ops disk-full branch.\n")


def test_exactly_100_gb_free_is_not_an_alert(box):
    assert run(box, str(box["log"]), avail=100).stdout.startswith("OK ")


def test_a_reading_less_than_a_day_old_gives_no_rate(box):
    earlier(box, 0.5, 100)
    result = run(box, str(box["log"]))
    assert result.stdout == "OK Claude VM disk: 69% used, 212 GB free of 678 GB\n"


def test_a_shrinking_disk_use_is_not_an_alert(box):
    earlier(box, 7, 600)
    result = run(box, str(box["log"]))
    assert result.stdout.startswith("OK ") and "growth -19.1 GB/day" in result.stdout and "days left" not in result.stdout


def test_a_damaged_last_log_line_does_not_stop_the_check(box):
    box["log"].parent.mkdir(parents=True)
    box["log"].write_text("garbage line\n")
    result = run(box, str(box["log"]))
    assert result.returncode == 0 and result.stdout == "OK Claude VM disk: 69% used, 212 GB free of 678 GB\n"
    assert box["log"].read_text().splitlines()[0] == "garbage line"


@pytest.mark.parametrize("env", [{"FAKE_DF_FAIL": "1"}, {"FAKE_DF_RAW": "df: something odd"}])
def test_an_unreadable_df_is_an_alert_and_writes_no_reading(box, env):
    result = run(box, str(box["log"]), **env)
    assert result.returncode == 0
    assert result.stdout == "ALERT Claude VM disk: cannot read df. Run the claude-vm-ops disk-full branch.\n"
    assert not box["log"].exists()


def test_the_output_is_one_line_that_starts_with_ok_or_alert(box):
    for kwargs in ({}, {"avail": 50}):
        out = run(box, str(box["log"]), **kwargs).stdout
        assert out.count("\n") == 1 and re.match(r"(OK|ALERT) ", out)


def test_help_prints_the_usage_and_does_not_log(box):
    result = run(box, "--help", str(box["log"]))
    assert result.returncode == 0 and "Usage: disk_weekly.sh [LOG]" in result.stdout
    assert not box["log"].exists()


def test_a_short_last_log_line_gives_no_rate(box):
    box["log"].parent.mkdir(parents=True)
    box["log"].write_text("1762000000\n")  # one whole number and nothing else
    result = run(box, str(box["log"]))
    assert result.stdout == "OK Claude VM disk: 69% used, 212 GB free of 678 GB\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="with no HOME, root would write the real /root log")
def test_a_missing_home_does_not_stop_the_check(box):
    env = {k: v for k, v in os.environ.items() if k != "HOME"}
    env.update(PATH=f"{box['bin']}{os.pathsep}{os.environ['PATH']}", FAKE_SIZE="678", FAKE_USED="466",
               FAKE_AVAIL="212", FAKE_PCT="69")
    result = subprocess.run(["bash", "-u", SCRIPT], capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0 and result.stdout.startswith("OK "), result.stderr
