# _find-python.sh - source this (bash), then call find_python. It sets and exports
# PYTHON_BIN to the path of a Python 3 that really runs, and returns 1 (PYTHON_BIN empty)
# when there is none. Run Python as "$PYTHON_BIN" ..., never as python3.
#
# Why: on Windows, python3 and python often resolve to the Microsoft Store App Execution Alias
# stub in ...\Microsoft\WindowsApps, which prints "Python was not found; run without arguments
# to install from the Microsoft Store" and exits non-zero. `command -v python3` still succeeds,
# so a script that trusts the first python3 on PATH fails, or skips its work, while a real
# Python sits later on PATH or behind the `py` launcher (seen 2026-11-26: gate-merge.sh said
# "checks are not green" on a repo with no checks; secret-run would not start).
#
# The probes run Python with -I (isolated), so a PYTHONPATH or a sitecustomize.py in the caller's
# folder never runs here.

_py_works() {
  "$1" -I -c 'import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)' > /dev/null 2>&1 < /dev/null
}

find_python() {
  local name p
  local -a store=()
  if [ -n "${PYTHON_BIN:-}" ] && _py_works "$PYTHON_BIN"; then
    export PYTHON_BIN
    return 0
  fi
  for name in python3 python; do
    while IFS= read -r p; do
      [ -n "$p" ] || continue
      case "$p" in
        *[Ww][Ii][Nn][Dd][Oo][Ww][Ss][Aa][Pp][Pp][Ss]/*) store+=("$p"); continue ;;
      esac
      if _py_works "$p"; then
        PYTHON_BIN=$p
        export PYTHON_BIN
        return 0
      fi
    done < <(type -aP "$name" 2> /dev/null)
  done
  if command -v py > /dev/null 2>&1; then
    p=$(py -3 -I -c 'import sys; print(sys.executable.replace("\\", "/"))' 2> /dev/null < /dev/null | tr -d '\r')
    if [ -n "$p" ] && _py_works "$p"; then
      PYTHON_BIN=$p
      export PYTHON_BIN
      return 0
    fi
  fi
  for p in ${store[@]+"${store[@]}"}; do
    if _py_works "$p"; then
      PYTHON_BIN=$p
      export PYTHON_BIN
      return 0
    fi
  done
  PYTHON_BIN=""
  return 1
}
