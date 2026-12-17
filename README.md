# context-memory

A local, portable, offline-first **Model Context Protocol (MCP) server** that gives OpenCode (or any MCP host) persistent cross-session memory: user preferences, coding style, architecture decisions, and environment quirks — loaded at session start instead of relearned every time.

## Quick install

```bash
git clone https://github.com/akanni-fijab/context-memory.git
cd context-memory
./install.sh --register     # deps + smoke test + registers with OpenCode
```

Options: `--db /path/to/memory.db` restores a backed-up database; `--register` adds the MCP block to `~/.config/opencode/opencode.json` automatically. Restart OpenCode afterwards.


- **Single-file storage** (SQLite, WAL mode) — trivial to back up, zero daemons
- **FTS5 full-text search** (BM25) built into stdlib SQLite — no embedding models in the default install
- **Fully offline** after `uv sync` — no network calls at runtime
- **Light footprint**: the only runtime dependency is the official `mcp` SDK

## Architecture

```
┌───────────────┐   stdio (JSON-RPC)   ┌──────────────────────────────┐
│   OpenCode    │ ◄──────────────────► │  server.py → MCPServer       │
│  (MCP host)   │                      │  context_memory/server.py    │
└───────────────┘                      │         │                    │
                                       │         ▼                    │
                                       │  context_memory/store.py     │
                                       │         │                    │
                                       │         ▼                    │
                                       │  SQLite  memory.db           │
                                       │   ├── entries (structured)   │
                                       │   ├── entries_fts (FTS5)     │
                                       │   └── meta (schema version)  │
                                       └──────────────────────────────┘
```

### Storage schema

| Table | Purpose |
|---|---|
| `entries` | Structured records: `scope` (`global` / project name), `category`, `title`, `content`, `tags`, `always_on`, timestamps, `status` (`active`/`deleted` — soft delete keeps audit history) |
| `entries_fts` | FTS5 **external-content** mirror of `entries` (title, content, tags), kept in sync by triggers; queries rank with BM25 |
| `meta` | Schema version for future migrations |

Uniqueness: an active entry is identified by `(scope, category, title)` — enforced by a partial unique index, so `upsert_context` never creates duplicates for the same rule.

### MCP tools & resources

| Tool | Purpose |
|---|---|
| `get_core_profile()` | Returns all `always_on` entries formatted for session bootstrap |
| `search_context(query, scope?, category?, limit?)` | BM25 keyword search for situational recall |
| `upsert_context(scope, category, title, content, tags?, always_on?)` | Create **or update** (same identity = update; enforces no-duplicate rule) |
| `update_context(entry_id, content?, always_on?)` | Partial edit of an existing entry |
| `delete_context(entry_id, hard?)` | Soft-delete (default) or erase |
| `list_context(scope?, category?)` | Compact audit listing |
| Resource `memory://core-profile` | Same data as `get_core_profile`, for hosts preferring resources |

### Dependencies (exact)

**Core** (installed by `uv sync`):
- `mcp[cli] >= 2.3` — official MCP Python SDK (v2, `MCPServer`, stdio transport)

**Dev:** `pytest >= 8`

**Optional semantic search** (`uv sync --extra semantic`) — *not installed by default*:
- `fastembed >= 0.10` (ONNX runtime; ~193 MB of Python deps, **no PyTorch**)
- `sqlite-vec >= 0.1.9`
- `numpy >= 1.26`
- Model weights: `BAAI/bge-small-en-v1.5` (~64 MB ONNX), downloaded once to the fastembed cache — default `~/.cache/fastembed`, override with `FASTEMBED_CACHE_PATH`. Fully offline afterwards.

## OpenCode integration

Add to your OpenCode config (`~/.config/opencode/opencode.json` or `opencode.jsonc`):

```json
{
  "mcp": {
    "context-memory": {
      "type": "local",
      "command": ["uv", "--directory", "/home/YOU/mcp-servers/context-memory", "run", "server.py"],
      "enabled": true
    }
  }
}
```

Then restart OpenCode. The agent can now call the tools; suggest starting sessions with *"load my core profile"*.

Environment variables (optional):
- `CONTEXT_DB_PATH` — override DB location (default `~/.local/share/context-memory/memory.db`)
- `CONTEXT_DB_PATH` is read by the server process, so set it in the MCP config's `environment` block if you use a non-default path.

## Migration guide (new laptop)

1. **Back up data** — one file:
   ```bash
   cp ~/.local/share/context-memory/memory.db /backup/
   ```
   (If you use the optional semantic extra, also copy `~/.cache/fastembed/` to skip the one-time model download.)
2. **Copy the project** — `git clone` or rsync `~/mcp-servers/context-memory/` (`.venv/` is git-ignored; it's regenerated).
3. **Install uv** on the new machine: `curl -LsSf https://astral.sh/uv/install.sh | sh` — uv pins and fetches CPython 3.12 automatically (`.python-version`).
4. **Restore deps identically**:
   ```bash
   cd ~/mcp-servers/context-memory && uv sync
   ```
   (`uv.lock` guarantees the same versions as the old machine.)
5. **Restore data**:
   ```bash
   mkdir -p ~/.local/share/context-memory && cp /backup/memory.db ~/.local/share/context-memory/
   ```
6. **Point OpenCode at it** — the config snippet above, with the new path.
7. **Verify**:
   ```bash
   uv run context-memory test      # round-trip smoke test
   uv run context-memory core      # your preferences print out
   ```
   Then in OpenCode: *"use context-memory, load my core profile"*.

## Debugging & maintenance

**Run standalone** (no OpenCode needed):
```bash
uv run server.py                    # stdio server; Ctrl+C to stop
uv run context-memory test          # read/write/upsert/search/delete round-trip
uv run pytest -q                    # unit test suite
```

**Inspect the database directly:**
```bash
sqlite3 ~/.local/share/context-memory/memory.db \
  "SELECT id, scope, category, title, always_on FROM entries WHERE status='active'"
sqlite3 memory.db "SELECT * FROM entries_fts WHERE entries_fts MATCH 'fingerprint'"
```

**Logs:** the server logs to **stderr** (visible in OpenCode's MCP server logs). stdout is reserved for the protocol — never `print()` from server code.

**Common issues:**
- *Server shows but tools missing* → OpenCode may be running an older MCP client revision; this server serves both 2025-era and 2026-07-28 revisions, so check OpenCode version instead.
- *DB locked* → only one writer at a time; WAL mode handles concurrent reads. Don't point `CONTEXT_DB_PATH` at a synced folder with file-locking quirks (Syncthing/Drive) — copy, don't share live.
- *Wrong DB after migration* → the server prints its DB path to stderr at startup.

**Upgrading safely:**
```bash
cd ~/mcp-servers/context-memory
uv lock --upgrade-package mcp       # upgrade just the SDK
uv run pytest -q                    # tests must pass
uv run context-memory test          # smoke test must pass
```
If OpenCode changes its MCP config format, only the JSON snippet above changes — the server itself is transport-agnostic stdio. Schema changes ship via `SCHEMA_VERSION` migrations in `store.py` (the DB auto-migrates on first open).

## Design notes / decisions log

- **FTS5 over embeddings by default**: a personal memory store is hundreds of entries; BM25 + scope/category filters beat vector search for exact rules at this scale, with zero model downloads. Semantic search ships as an optional extra once confirmed.
- **Soft delete** preserves audit history; `hard=true` truly erases.
- **stdout discipline**: MCP stdio transports corrupt on stray stdout writes; all diagnostics go to stderr (the SDK also enforces this in v2).
