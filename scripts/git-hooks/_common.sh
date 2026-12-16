# Shared helpers for the git hooks. Sourced, not executed.
# The hooks never check the working tree: they export the exact content being committed
# or pushed into a temporary directory and run the checks there.

ROOT="$(git rev-parse --show-toplevel)"

step() { printf '\n\033[1m▶ %s\033[0m\n' "$1"; }
die()  { printf '\033[31m%s\033[0m\n' "$1" >&2; exit 1; }

# Python from, in order: $WDMS_VENV, this worktree's .venv, the main checkout's .venv.
# Handles both venv layouts: bin/python (Linux, macOS) and Scripts/python.exe (Windows, Git Bash).
find_python() {
  local main; main="$(cd "$ROOT" && cd "$(git rev-parse --git-common-dir)/.." && pwd)"
  local d exe
  for d in "${WDMS_VENV:-}" "$ROOT/.venv" "$main/.venv"; do
    [ -n "$d" ] || continue
    for exe in "$d/bin/python" "$d/Scripts/python.exe"; do
      if [ -x "$exe" ]; then echo "$exe"; return 0; fi
    done
  done
  return 1
}

# A console script installed next to the venv's Python (lint-imports, lint-imports.exe, ...).
venv_tool() {
  local dir; dir="$(dirname "$PY")"
  if [ -x "$dir/$1" ]; then echo "$dir/$1"; elif [ -x "$dir/$1.exe" ]; then echo "$dir/$1.exe"; else return 1; fi
}

# Run a command; print its full output only if it fails.
quiet() {
  local out rc=0
  out=$("$@" 2>&1) || rc=$?
  [ "$rc" -eq 0 ] || printf '%s\n' "$out"
  return "$rc"
}
