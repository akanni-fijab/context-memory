"""MCP server exposing persistent cross-session memory.

Runs over stdio (launched by OpenCode via `uv run server.py`).
All logging goes to stderr — stdout is the protocol channel.
"""

from __future__ import annotations

import logging
import sys

from mcp.server.mcpserver import MCPServer

from context_memory.store import DEFAULT_DB_PATH, Entry, Store

# --- stderr-only logging (stdout belongs to the MCP protocol) ---------------
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
logger = logging.getLogger("context-memory.server")

store = Store()

mcp = MCPServer(
    "context-memory",
    instructions=(
        "Persistent cross-session memory for the user. "
        "At session start call get_core_profile() to load always-on preferences, "
        "and search_context() for task-relevant past decisions. "
        "Persist durable facts (preferences, repeated corrections, stable decisions) "
        "with upsert_context(); prune with delete_context()/update_context() instead of "
        "appending duplicates. Never store secrets or transient debugging state."
    ),
)


# ----------------------------------------------------------------- helpers


def _entry_block(e: Entry) -> str:
    tags = f" [tags: {', '.join(e.tags)}]" if e.tags else ""
    return f"### {e.title}{tags}\n(scope={e.scope} category={e.category} id={e.id})\n{e.content}"


def _entry_json(e: Entry) -> dict:
    return e.full()


# ------------------------------------------------------------------- tools


@mcp.tool()
def get_core_profile() -> str:
    """Load all always-on core preferences (user habits, coding style, workflow
    rules). Call this at the start of every session before planning work."""
    entries = store.get_core_profile()
    if not entries:
        return "No always-on entries stored yet."
    return "\n\n".join(_entry_block(e) for e in entries)


@mcp.tool()
def search_context(
    query: str,
    scope: str | None = None,
    category: str | None = None,
    limit: int = 10,
) -> str:
    """Full-text (BM25) search over stored memory. Use for situational recall of
    past decisions and notes. `scope` filters 'global' vs a project name;
    `category` filters e.g. 'environment', 'style', 'architecture'."""
    results = store.search(query, scope=scope, category=category, limit=limit)
    if not results:
        return f"No matches for {query!r}."
    return "\n\n".join(_entry_block(e) for e in results)


@mcp.tool()
def upsert_context(
    scope: str,
    category: str,
    title: str,
    content: str,
    tags: list[str] | None = None,
    always_on: bool = False,
) -> str:
    """Store or update a durable memory. Match key is (scope, category, title) —
    re-calling with the same title updates the existing entry (never duplicates).
    scope: 'global' for personal habits, or the project name.
    always_on: true for preferences that must load in every session."""
    entry, created = store.upsert(
        scope=scope,
        category=category,
        title=title,
        content=content,
        tags=tags,
        always_on=always_on,
    )
    verb = "created" if created else "updated"
    return f"{verb}: id={entry.id} [{entry.scope}/{entry.category}] {entry.title}"


@mcp.tool()
def update_context(entry_id: int, content: str | None = None, always_on: bool | None = None) -> str:
    """Edit an existing entry by id (partial update). Use to refresh outdated
    memories instead of saving a new copy."""
    fields: dict = {}
    if content is not None:
        fields["content"] = content
    if always_on is not None:
        fields["always_on"] = always_on
    entry = store.update(entry_id, **fields)
    return f"updated: id={entry.id} [{entry.scope}/{entry.category}] {entry.title}"


@mcp.tool()
def delete_context(entry_id: int, hard: bool = False) -> str:
    """Remove a memory (soft-delete keeps an audit row; hard=true erases it).
    Use when an entry is wrong or obsolete so memory stays accurate."""
    ok = store.delete(entry_id, hard=hard)
    return f"{'hard-deleted' if hard else 'soft-deleted'} id={entry_id}" if ok else f"id={entry_id} not found"


@mcp.tool()
def list_context(scope: str | None = None, category: str | None = None) -> str:
    """Compact audit listing of stored memories (id, scope, category, title).
    Fetch full content via search_context or get-by-id when needed."""
    entries = store.list_entries(scope=scope, category=category)
    if not entries:
        return "No stored entries."
    lines = [f"{e.id:>4}  {e.scope}/{e.category:<12} {e.title}{'  [always-on]' if e.always_on else ''}" for e in entries]
    return "\n".join(lines)


# ---------------------------------------------------------------- resource


@mcp.resource("memory://core-profile")
def core_profile_resource() -> str:
    """Always-on core profile as an MCP resource (same data as get_core_profile)."""
    entries = store.get_core_profile()
    if not entries:
        return "No always-on entries stored yet."
    return "\n\n".join(_entry_block(e) for e in entries)


def main() -> None:
    logger.info("context-memory starting; db=%s", DEFAULT_DB_PATH)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
