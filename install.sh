#!/usr/bin/env bash
# context-memory installer — sets up the MCP server for OpenCode on a fresh machine.
# Usage:
#   ./install.sh                 # install into ~/mcp-servers/context-memory
#   ./install.sh --db /path/to/memory.db   # restore an existing database
#   ./install.sh --register      # also add the server to ~/.config/opencode/opencode.json
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${CONTEXT_MEMORY_DIR:-$HOME/mcp-servers/context-memory}"
DB_RESTORE=""
REGISTER=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --db) DB_RESTORE="$2"; shift 2 ;;
    --register) REGISTER=true; shift ;;
    *) echo "unknown option: $1" >&2; exit 1 ;;
  esac
done

echo "==> checking prerequisites"
command -v git >/dev/null || { echo "git is required"; exit 1; }
if ! command -v uv >/dev/null; then
  echo "==> installing uv"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "==> placing project at $TARGET"
if [[ "$REPO_DIR" != "$TARGET" ]]; then
  if [[ -d "$TARGET/.git" ]]; then
    git -C "$TARGET" pull --ff-only || true
  else
    mkdir -p "$(dirname "$TARGET")"
    cp -r "$REPO_DIR" "$TARGET"
  fi
fi
cd "$TARGET"

echo "==> syncing dependencies (uv)"
uv sync

if [[ -n "$DB_RESTORE" ]]; then
  echo "==> restoring database from $DB_RESTORE"
  mkdir -p "${CONTEXT_DB_PATH%/*}" 2>/dev/null || true
  mkdir -p "$HOME/.local/share/context-memory"
  cp "$DB_RESTORE" "${CONTEXT_DB_PATH:-$HOME/.local/share/context-memory/memory.db}"
fi

echo "==> running smoke test"
uv run context-memory test

if [[ "$REGISTER" == true ]]; then
  CFG="$HOME/.config/opencode/opencode.json"
  echo "==> registering in $CFG"
  python3 - "$TARGET" "$CFG" <<'PY'
import json, os, sys
target, cfg = sys.argv[1], sys.argv[2]
os.makedirs(os.path.dirname(cfg), exist_ok=True)
data = {}
if os.path.exists(cfg):
    with open(cfg) as f:
        txt = f.read().strip()
    data = json.loads(txt) if txt else {}
mcp = data.setdefault("mcp", {})
mcp["context-memory"] = {
    "type": "local",
    "command": ["uv", "--directory", target, "run", "server.py"],
    "enabled": True,
}
with open(cfg, "w") as f:
    json.dump(data, f, indent=2)
print("registered context-memory in", cfg)
PY
fi

echo
echo "==> done."
echo "    DB: ${CONTEXT_DB_PATH:-$HOME/.local/share/context-memory/memory.db}"
echo "    Restart OpenCode, then try: \"use context-memory, load my core profile\""
[[ "$REGISTER" == true ]] || echo "    (not registered — add the mcp block from README.md, or re-run with --register)"
