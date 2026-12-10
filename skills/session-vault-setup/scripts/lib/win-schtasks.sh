#!/usr/bin/env bash
# Helpers to render Windows Task Scheduler artifacts SAFELY. Sourced by setup-vault.sh; kept in a
# lib so the quoting can be tested on Linux (bash quoting is identical cross-platform). Paths on
# Windows can contain spaces ("Program Files (x86)"), apostrophes ("O'Brien"), and & ("R&D"); each
# must survive both cmd.exe (the .cmd wrapper) and bash (the -lc payload).

# Single-quote-escape $1 for embedding inside a bash single-quoted string ('  ->  '\'').
vault_sq() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }

# The bash -lc payload: prepend the SDK bin + local bin/ to PATH (literal $PATH stays for runtime),
# then run the job. PATH_VALUE is single-quote-escaped; RUN_CMD must already be escaped by the caller.
vault_win_bash_payload() {  # PATH_VALUE RUN_CMD
  # $PATH is deliberately literal: bash expands it at run time, not now.
  # shellcheck disable=SC2016
  printf 'export PATH=%s:$PATH; %s' "$(vault_sq "$1")" "$2"
}

# Render the .cmd wrapper body (CRLF line ends for cmd.exe). `set "VAR=VAL"` quoting protects the
# batch metacharacters & | < > ^ in the values.
vault_win_cmd_body() {  # BASH_EXE GCLOUD_CONFIG CLOUDSDK_PYTHON PAYLOAD
  printf '@echo off\r\n'
  # The scheduled python jobs read files as cp1252 otherwise.
  printf 'set "PYTHONUTF8=1"\r\n'
  printf 'set "CLOUDSDK_CONFIG=%s"\r\n' "$2"
  [ -n "$3" ] && printf 'set "CLOUDSDK_PYTHON=%s"\r\n' "$3"
  printf '"%s" -lc "%s"\r\n' "$1" "$4"
}

# The schtasks /TR value: the wrapper path wrapped in embedded double quotes, so a space in the
# path does not split the scheduled command.
vault_win_tr_arg() { printf '"%s"' "$1"; }
