"""CLI smoke test / management tool. Works independently of OpenCode.

Usage examples:
    uv run context-memory test            # full write/upsert/search/delete round-trip
    uv run context-memory add global environment "title" "content" --tags a,b --always-on
    uv run context-memory search "query terms" [--scope global]
    uv run context-memory list [--scope global]
    uv run context-memory core            # print always-on profile
    uv run context-memory delete 3 --hard
    uv run context-memory stats
"""

from __future__ import annotations

import argparse
import sys

from context_memory.store import Entry, Store


def _print_entries(entries: list[Entry], full: bool = False) -> None:
    if not entries:
        print("(none)")
        return
    for e in entries:
        if full:
            print(f"[{e.id}] {e.scope}/{e.category}  {e.title}  tags={e.tags}  always_on={e.always_on}")
            print(f"    {e.content}\n")
        else:
            print(f"[{e.id}] {e.scope}/{e.category}  {e.title}  ({e.updated_at})")


def cmd_test(store: Store, _: argparse.Namespace) -> int:
    """End-to-end round trip: create, upsert-update, core, search, delete."""
    title = "__smoke_test_entry__"
    e, created = store.upsert(
        scope="global",
        category="smoke",
        title=title,
        content="first version of the smoke test entry",
        tags=["smoke"],
    )
    assert created and e.id is not None, "create failed"
    print(f"create: ok id={e.id}")

    e2, created = store.upsert(
        scope="global",
        category="smoke",
        title=title,
        content="second version of the smoke test entry",
        always_on=True,
    )
    assert not created and e2.id == e.id and "second version" in e2.content, "upsert-update failed"
    assert e2.always_on, "always_on update failed"
    print("upsert-update (no duplicate): ok")

    core = store.get_core_profile()
    assert any(x.id == e.id for x in core), "core profile missing entry"
    print("core profile: ok")

    hits = store.search("second version smoke")
    assert any(x.id == e.id for x in hits), "FTS search failed"
    print(f"search (BM25): ok ({len(hits)} hit(s))")

    hits2 = store.search("completelyunrelatedwordzzz")
    assert not any(x.id == e.id for x in hits2), "FTS false positive"
    print("search (negative): ok")

    assert store.delete(e.id), "delete failed"
    assert store.get(e.id) is None, "entry visible after delete"
    assert not any(x.id == e.id for x in store.search("second version smoke")), "deleted entry still in FTS"
    print("delete + FTS eviction: ok")

    store.delete(e.id, hard=True)
    print("hard delete: ok")
    print("ALL SMOKE TESTS PASSED")
    return 0


def cmd_add(store: Store, ns: argparse.Namespace) -> int:
    e, created = store.upsert(
        scope=ns.scope,
        category=ns.category,
        title=ns.title,
        content=ns.content,
        tags=ns.tags.split(",") if ns.tags else None,
        always_on=ns.always_on,
    )
    print(f"{'created' if created else 'updated'} id={e.id}")
    return 0


def cmd_search(store: Store, ns: argparse.Namespace) -> int:
    _print_entries(store.search(ns.query, scope=ns.scope, category=ns.category, limit=ns.limit), full=True)
    return 0


def cmd_list(store: Store, ns: argparse.Namespace) -> int:
    _print_entries(store.list_entries(scope=ns.scope, category=ns.category))
    return 0


def cmd_core(store: Store, _: argparse.Namespace) -> int:
    _print_entries(store.get_core_profile(), full=True)
    return 0


def cmd_delete(store: Store, ns: argparse.Namespace) -> int:
    ok = store.delete(ns.id, hard=ns.hard)
    print(f"{'hard-' if ns.hard else 'soft-'}deleted id={ns.id}" if ok else f"id={ns.id} not found")
    return 0 if ok else 1


def cmd_stats(store: Store, _: argparse.Namespace) -> int:
    for k, v in store.stats().items():
        print(f"{k}: {v}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="context-memory", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("test", help="run the built-in round-trip smoke test")
    t.set_defaults(func=cmd_test)

    a = sub.add_parser("add", help="add or update an entry")
    a.add_argument("scope")
    a.add_argument("category")
    a.add_argument("title")
    a.add_argument("content")
    a.add_argument("--tags", default="")
    a.add_argument("--always-on", action="store_true")
    a.set_defaults(func=cmd_add)

    s = sub.add_parser("search", help="FTS5 search")
    s.add_argument("query")
    s.add_argument("--scope")
    s.add_argument("--category")
    s.add_argument("--limit", type=int, default=10)
    s.set_defaults(func=cmd_search)

    l = sub.add_parser("list", help="list entries (compact)")
    l.add_argument("--scope")
    l.add_argument("--category")
    l.set_defaults(func=cmd_list)

    c = sub.add_parser("core", help="print always-on core profile")
    c.set_defaults(func=cmd_core)

    d = sub.add_parser("delete", help="delete an entry by id")
    d.add_argument("id", type=int)
    d.add_argument("--hard", action="store_true")
    d.set_defaults(func=cmd_delete)

    st = sub.add_parser("stats", help="database stats")
    st.set_defaults(func=cmd_stats)

    ns = p.parse_args(argv)
    store = Store()
    try:
        return ns.func(store, ns)
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
