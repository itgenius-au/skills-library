#!/usr/bin/env python3
"""Shared config-loader for the session-vault-setup skill's scripts.

Every script (the bash hooks, the python syncers, the setup installer) resolves
its BigQuery / GCS / offset settings HERE, from ~/.claude/session-vault-setup.config.json
(or the SESSION_VAULT_CONFIG env var), so no personal project id, dataset, service account,
or path is ever hardcoded.

Usage:
  Bash callers:    eval "$(python3 "$DIR/_vault.py" --shell-env)"   # exports VAULT_*; always exits 0
  Python callers:  import _vault; cfg = _vault.resolve()
  Setup / preflight: python3 _vault.py --check                      # human-readable; non-zero if misconfigured
  Machine JSON:    python3 _vault.py --json

Stdlib only (json, os, shlex, sys) so it runs on any system python3.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

# Config-path resolution. An explicit SESSION_VAULT_CONFIG env override (set and
# non-empty) always wins and is honored unconditionally (no existence check);
# otherwise defaults to ~/.claude/session-vault-setup.config.json.
# SESSION_VAULT_CONFIG is used by tests and by a scratch-dataset dry-run.
def _config_path():
    val = os.environ.get("SESSION_VAULT_CONFIG")
    if val:  # set and non-empty
        return os.path.expanduser(val)
    return os.path.expanduser("~/.claude/session-vault-setup.config.json")

DEFAULTS = {
    "bq_dataset": "claude_memory_vault",
    "sa_secret_name": "local-session-sync-sa-key",
    "gcloud_config_dir": "~/.config/gcloud-vault",
    "offset_state_dir": "~/.claude/hooks/.offsets",
}


def load_config():
    """Read the resolved config file (empty dict if absent/invalid)."""
    try:
        with open(_config_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _expand(path):
    return os.path.expanduser(path) if path else path


def resolve(config=None):
    """Resolve the full logging config, applying defaults and fallbacks.

    bq_project falls back to gcp.personal_project. The GCS backup bucket
    defaults to '<project>-claude-vault-backup' when unset. Paths are expanded.
    """
    cfg = config if config is not None else load_config()
    logging = cfg.get("logging", {}) or {}
    gcp = cfg.get("gcp", {}) or {}
    person = cfg.get("person", {}) or {}

    project = (logging.get("bq_project") or gcp.get("personal_project") or "").strip()
    dataset = (logging.get("bq_dataset") or DEFAULTS["bq_dataset"]).strip()
    bucket = (logging.get("gcs_backup_bucket") or "").strip()
    if not bucket and project:
        bucket = "%s-claude-vault-backup" % project

    return {
        "enabled": bool(logging.get("enabled", False)),
        "heartbeat_enabled": bool(logging.get("heartbeat_enabled", False)),
        "backup_enabled": bool(logging.get("backup_enabled", False)),
        "bq_project": project,
        "bq_dataset": dataset,
        "messages_table": "%s.messages" % dataset,
        "heartbeat_table": "%s.session_heartbeat" % dataset,
        "gcloud_config_dir": _expand(logging.get("gcloud_config_dir") or DEFAULTS["gcloud_config_dir"]),
        "offset_state_dir": _expand(logging.get("offset_state_dir") or DEFAULTS["offset_state_dir"]),
        "sa_secret_name": (logging.get("sa_secret_name") or DEFAULTS["sa_secret_name"]).strip(),
        "gcs_backup_bucket": bucket,
        "machine_name": (person.get("machine_name") or "").strip(),
        # Windows only (trap 1): the SDK's bundled python, pinned so bq does not resolve the
        # Microsoft Store stub. Machine-local, non-secret; empty (and omitted from the env) elsewhere.
        "cloudsdk_python": _expand((logging.get("cloudsdk_python") or "").strip()),
        # The folder(s) holding gcloud and bq, ':'-separated, saved by setup on macOS/Linux. Every
        # vault script adds them to the END of its PATH, so a hook or background job finds the SDK
        # even when only the user's terminal profile puts it on PATH. Empty elsewhere.
        "cloudsdk_bin": ":".join(
            _expand(p) for p in str(logging.get("cloudsdk_bin") or "").strip().split(":") if p
        ),
        # Privacy: redact high-confidence secrets before upload (default ON); exclude whole
        # projects from the bulk sync by glob on their project_dir (default: none).
        "redact_secrets": bool(logging.get("redact_secrets", True)),
        # Antigravity capture is part of the vault by default, so no conversation goes missing;
        # set logging.antigravity to false to leave it out (the Antigravity syncer then no-ops).
        "antigravity": bool(logging.get("antigravity", True)),
        "exclude_project_globs": _globs(logging.get("exclude_project_globs")),
    }


def _globs(raw):
    """Normalise exclude_project_globs to a list of non-empty strings. A bare string is treated as
    a single glob (not iterated char-by-char), so a misconfiguration never silently excludes
    everything or nothing."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [g for g in raw if isinstance(g, str) and g]


def is_excluded(project_dir, globs):
    """True if project_dir matches any exclude glob (fnmatch)."""
    import fnmatch
    return any(fnmatch.fnmatch(project_dir, g) for g in (globs or []))


def missing_keys(r):
    """Required config for an ENABLED vault. Empty list = OK to run."""
    missing = []
    if not r["bq_project"]:
        missing.append("logging.bq_project (or gcp.personal_project)")
    if r["backup_enabled"] and not r["gcs_backup_bucket"]:
        missing.append("logging.gcs_backup_bucket")
    return missing


# Tools every vault operation needs on PATH. A config that parses is not enough:
# a broken install looks identical to a working one until the first insert fails.
REQUIRED_TOOLS = ("gcloud", "bq", "jq", "python3")


def _gcloud_logged_in():
    """True if the default gcloud config has an ACTIVE account, False if not,
    None if gcloud cannot be run (so callers can tell 'no account' from 'no gcloud')."""
    try:
        out = subprocess.run(
            [(shutil.which("gcloud") or "gcloud"), "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return bool(out.stdout.decode("utf-8", "replace").strip())


def preflight(which=None, auth_check=None):
    """Live preflight for --check: which() the required tools and probe gcloud login.

    which/auth_check are injectable for tests. logged_in stays None when gcloud is
    missing (auth is not probed) or cannot be run.
    """
    which = which or shutil.which
    missing = [t for t in REQUIRED_TOOLS if not which(t)]
    logged_in = None
    if "gcloud" not in missing:
        checker = auth_check if auth_check is not None else _gcloud_logged_in
        logged_in = checker()
    return {"missing_tools": list(missing), "logged_in": logged_in}


def check_exit(r, pf, require_auth):
    """Compute (exit_code, problems) for --check from resolve() r and preflight() pf.

    Missing tools are always fatal (the vault cannot run without them). Missing config
    is fatal only for an ENABLED vault. A missing gcloud login is fatal only when
    require_auth is set (setup's real run passes it; a bare --check / --dry-run does not,
    so dry-run stays credential-free)."""
    problems = []
    if pf["missing_tools"]:
        problems.append(
            "missing required tools on PATH: %s (install the Google Cloud SDK + jq)"
            % ", ".join(pf["missing_tools"])
        )
    if r["enabled"]:
        for m in missing_keys(r):
            problems.append("missing config: %s" % m)
    if require_auth and pf["logged_in"] is not True:
        if pf["logged_in"] is None:
            problems.append(
                "gcloud could not be run to check login (timeout or error); "
                "make sure gcloud works, then re-run"
            )
        else:
            problems.append(
                "gcloud is not logged in (no ACTIVE account in the default config); "
                "run `gcloud auth login`"
            )
    return (1 if problems else 0, problems)


def _shell_env(r):
    def q(v):
        if isinstance(v, bool):
            return "1" if v else "0"
        return shlex.quote(str(v))

    pairs = [
        ("VAULT_ENABLED", r["enabled"]),
        ("VAULT_HEARTBEAT_ENABLED", r["heartbeat_enabled"]),
        ("VAULT_BACKUP_ENABLED", r["backup_enabled"]),
        ("VAULT_BQ_PROJECT", r["bq_project"]),
        ("VAULT_BQ_DATASET", r["bq_dataset"]),
        ("VAULT_MESSAGES_TABLE", r["messages_table"]),
        ("VAULT_HEARTBEAT_TABLE", r["heartbeat_table"]),
        ("VAULT_GCLOUD_CONFIG", r["gcloud_config_dir"]),
        ("VAULT_OFFSET_DIR", r["offset_state_dir"]),
        ("VAULT_SA_SECRET", r["sa_secret_name"]),
        ("VAULT_GCS_BUCKET", r["gcs_backup_bucket"]),
        ("VAULT_MACHINE_NAME", r["machine_name"]),
        ("VAULT_REDACT_SECRETS", r["redact_secrets"]),
        ("VAULT_ANTIGRAVITY", r["antigravity"]),
    ]
    lines = ["export %s=%s" % (k, q(v)) for k, v in pairs]
    # CLOUDSDK_PYTHON is what `bq` itself reads (not a VAULT_ var); emit it only when pinned, so
    # non-Windows installs are byte-for-byte unchanged.
    if r.get("cloudsdk_python"):
        lines.append("export CLOUDSDK_PYTHON=%s" % q(r["cloudsdk_python"]))
    # The Cloud SDK folder, appended to the caller's PATH (which this process inherited), so a tool
    # the caller already finds still wins. Emitted only when set: other installs are unchanged. A
    # caller with no PATH at all searches a default list; keep that list ahead of the SDK folder.
    if os.name == "nt":
        # Native Windows python sees PATH as C:\a;C:\b (MSYS converts it on exec), so joining
        # here would hand bash a broken PATH. Let bash append the MSYS-form folders itself.
        extra = [p for p in (r.get("cloudsdk_bin") or "").split(":") if p]
        if extra:
            lines.append('export PATH="$PATH"' + "".join(":" + q(p) for p in extra))
        return "\n".join(lines)
    path = _path_with_cloudsdk_bin(r, os.environ.get("PATH", os.defpath), ":")
    if path is not None:
        lines.append("export PATH=%s" % q(path))
    return "\n".join(lines)


def _path_with_cloudsdk_bin(r, current, sep):
    """The current PATH, unchanged, plus each logging.cloudsdk_bin folder not already on it; None
    when unset. Existing entries (empty ones too) keep their place and order."""
    extra = [p for p in (r.get("cloudsdk_bin") or "").split(":") if p]
    if not extra:
        return None
    present = current.split(sep) if current else []
    added = []
    for p in extra:
        if p not in present and p not in added:
            added.append(p)
    return sep.join(([current] if current else []) + added)


def native_path(p):
    """On native Windows python, turn an MSYS path (/c/Users/you) into C:\\Users\\you, so a native
    tool (bq.cmd, gcloud.cmd) can read it; everything else is returned unchanged. The config keeps
    the MSYS form because the bash scripts use it."""
    if os.name == "nt" and p:
        m = re.match(r"^/([A-Za-z])(?:/(.*))?$", p)
        if m:
            return m.group(1).upper() + ":\\" + (m.group(2) or "").replace("/", "\\")
    return p


def bq_exe():
    """The bq command for subprocess. On Windows the Cloud SDK ships bq.cmd, which subprocess
    (shell=False) does not find from the bare name; shutil.which honours PATHEXT. Call this after
    PATH is final (add_cloudsdk_bin_to_path)."""
    if os.name == "nt":
        # Python 3.12.0's shutil.which tries the bare name before PATHEXT and can return the SDK's
        # POSIX `bq` script, which subprocess cannot start; ask for bq.cmd first.
        return shutil.which("bq.cmd") or shutil.which("bq") or "bq"
    return shutil.which("bq") or "bq"


def add_cloudsdk_bin_to_path(r, environ=None):
    """Append logging.cloudsdk_bin to PATH for a Python job the scheduler starts directly (the
    bash scripts get it from --shell-env). The caller's own tools still win."""
    env = os.environ if environ is None else environ
    if os.name == "nt":  # the config holds MSYS paths; a native PATH needs C:\ form
        dirs = [native_path(p) for p in (r.get("cloudsdk_bin") or "").split(":") if p]
        if dirs:
            current = env.get("PATH", os.defpath)
            present = current.split(os.pathsep) if current else []
            added = [d for d in dict.fromkeys(dirs) if d not in present]
            if added:
                env["PATH"] = os.pathsep.join(([current] if current else []) + added)
            return
    path = _path_with_cloudsdk_bin(r, env.get("PATH", os.defpath), os.pathsep)
    if path is not None:
        env["PATH"] = path


def set_cloudsdk_python(path, config_path=None):
    """Write logging.cloudsdk_python into the config (idempotent, with a .bak). Machine-local,
    non-secret path; keeps JSON handling in python so setup never hand-edits the file. Never
    replaces a value already set. Returns 0/1."""
    return _set_logging_value("cloudsdk_python", path, replace=False, config_path=config_path)


def set_cloudsdk_bin(dirs, config_path=None):
    """Write logging.cloudsdk_bin (the folder(s) holding gcloud and bq). Setup finds the value, so
    a stale one (the SDK moved) is replaced, with a .bak; an equal one is left alone, unwritten."""
    return _set_logging_value("cloudsdk_bin", dirs, replace=True, config_path=config_path)


def _write_json_atomic(path, obj):
    """Write obj as JSON to a temp file beside the real file, then rename it into place. A failed
    or killed write leaves the old config whole: a partial one reads as {}, and every hook would
    then log nothing. A symlinked config keeps its link (the target is replaced, not the link)."""
    real = os.path.realpath(path)
    fd, tmp = tempfile.mkstemp(prefix=".session-vault-config-", suffix=".tmp", dir=os.path.dirname(real))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(real):
            shutil.copymode(real, tmp)  # keep the config's permissions
        os.replace(tmp, real)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _set_logging_value(key, value, replace, config_path=None):
    """Set logging.<key> in the config with a .bak. Returns 0/1."""
    cp = config_path or _config_path()
    try:
        with open(cp, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}
    except (OSError, ValueError) as e:
        print("cannot read config %s: %s" % (cp, e), file=sys.stderr)
        return 1
    logging = cfg.get("logging")
    if logging is None:
        logging = {}
        cfg["logging"] = logging
    if not isinstance(logging, dict):
        print("logging block in %s is not an object; leaving it" % cp, file=sys.stderr)
        return 1
    current = logging.get(key)
    if current and (current == value or not replace):
        print("logging.%s already set (%s); leaving it" % (key, current))
        return 0
    try:
        if os.path.exists(cp):
            shutil.copy2(cp, cp + ".bak")
        logging[key] = value
        _write_json_atomic(cp, cfg)
    except OSError as e:
        print("cannot write config %s: %s" % (cp, e), file=sys.stderr)
        return 1
    print("set logging.%s=%s in %s (backup %s.bak)" % (key, value, cp, cp))
    return 0


def main(argv):
    for flag, setter in (("--set-cloudsdk-python", set_cloudsdk_python),
                         ("--set-cloudsdk-bin", set_cloudsdk_bin)):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 >= len(argv) or not argv[i + 1]:
                print("%s needs a value" % flag, file=sys.stderr)
                return 2
            return setter(argv[i + 1])
    if "--excluded" in argv:
        # Exit 0 if ANY candidate (the reconstructed project_dir AND the on-disk cache key, which is
        # exact even when the path contains a hyphen) matches an exclude glob; 1 if none; 2 on error.
        i = argv.index("--excluded")
        cands = argv[i + 1:]
        if not cands:
            print("--excluded needs at least one path", file=sys.stderr)
            return 2
        try:
            globs = resolve()["exclude_project_globs"]
            return 0 if any(is_excluded(c, globs) for c in cands) else 1
        except Exception as e:  # never let an error read as "not excluded" - caller fails closed on >=2
            print("--excluded: error resolving exclusion: %s" % e, file=sys.stderr)
            return 2
    r = resolve()
    if "--shell-env" in argv:
        # Always succeed: bash hooks stay best-effort and must never be blocked
        # by a config problem. Enforcement lives in --check (used by setup).
        print(_shell_env(r))
        return 0
    if "--json" in argv:
        print(json.dumps(r, indent=2))
        return 0
    # default and --check: human-readable resolution + live preflight + validation.
    for k in sorted(r):
        print("%s: %s" % (k, r[k]))

    pf = preflight()
    print("\npreflight:")
    for t in REQUIRED_TOOLS:
        print("  %-8s %s" % (t + ":", "MISSING" if t in pf["missing_tools"] else "ok"))
    if pf["logged_in"] is None:
        print("  gcloud auth: unknown (gcloud not runnable)")
    elif pf["logged_in"]:
        print("  gcloud auth: ACTIVE account present")
    else:
        print("  gcloud auth: no ACTIVE account")

    if not r["enabled"]:
        print("\nlogging.enabled is false - the vault is off (nothing is written).")

    require_auth = "--require-auth" in argv
    code, problems = check_exit(r, pf, require_auth)
    if code != 0:
        print("\nPREFLIGHT FAILED:", file=sys.stderr)
        for p in problems:
            print("  - %s" % p, file=sys.stderr)
        if any("missing config" in p for p in problems):
            print(
                "\nCopy templates/session-vault-setup.config.example.json to %s and fill in your GCP project."
                % _config_path(),
                file=sys.stderr,
            )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
