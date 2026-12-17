from __future__ import annotations

import pytest

from context_memory.store import Store


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def test_create_and_get(store: Store):
    e, created = store.upsert(
        scope="global", category="style", title="prefer uv", content="Use uv for python deps."
    )
    assert created
    got = store.get(e.id)
    assert got is not None and got.title == "prefer uv"
    assert got.tags == []


def test_upsert_updates_not_duplicates(store: Store):
    e1, c1 = store.upsert(scope="global", category="style", title="t", content="v1")
    e2, c2 = store.upsert(scope="global", category="style", title="t", content="v2")
    assert c1 and not c2 and e2.id == e1.id
    assert e2.content == "v2"
    assert len(store.list_entries()) == 1


def test_upsert_validates(store: Store):
    with pytest.raises(ValueError):
        store.upsert(scope="g", category="c", title="  ", content="x")
    with pytest.raises(ValueError):
        store.upsert(scope="g", category="c", title="t", content="")


def test_search_fts(store: Store):
    store.upsert(scope="global", category="env", title="fingerprint sudo", content="sudo uses pam_fprintd and needs the fingerprint reader")
    store.upsert(scope="proj", category="arch", title="db choice", content="we chose sqlite over postgres")
    hits = store.search("fingerprint")
    assert len(hits) == 1 and hits[0].title == "fingerprint sudo"
    assert not store.search("postgres", scope="global")  # scope filter excludes proj hit
    assert store.search("zzznothing") == []


def test_core_profile_and_always_on_toggle(store: Store):
    e, _ = store.upsert(scope="global", category="workflow", title="research first", content="cite sources", always_on=False)
    assert store.get_core_profile() == []
    store.update(e.id, always_on=True)
    assert [x.id for x in store.get_core_profile()] == [e.id]


def test_update_fields_and_validation(store: Store):
    e, _ = store.upsert(scope="global", category="c", title="t", content="x", tags=["a"])
    e2 = store.update(e.id, content="y", tags=["a", "b"], category="renamed")
    assert e2.content == "y" and e2.tags == ["a", "b"] and e2.category == "renamed"
    with pytest.raises(ValueError):
        store.update(e.id, content="  ")
    with pytest.raises(ValueError):
        store.update(e.id, secret="nope")
    with pytest.raises(KeyError):
        store.update(999, content="no such entry")


def test_soft_delete_hides_everywhere(store: Store):
    e, _ = store.upsert(scope="global", category="c", title="obsolete rule", content="old text")
    assert store.delete(e.id)
    assert store.get(e.id) is None
    assert store.list_entries() == []
    assert store.search("old text") == []
    assert not store.delete(e.id)  # already gone


def test_hard_delete(store: Store):
    e, _ = store.upsert(scope="global", category="c", title="gone", content="x")
    assert store.delete(e.id, hard=True)
    assert store.list_entries(include_deleted=True) == []


def test_same_identity_different_scopes(store: Store):
    store.upsert(scope="global", category="c", title="t", content="global version")
    store.upsert(scope="myproj", category="c", title="t", content="project version")
    assert len(store.list_entries()) == 2
    hits = store.search("project version")
    assert len(hits) == 1 and hits[0].scope == "myproj"


def test_stats(store: Store):
    store.upsert(scope="global", category="c", title="a", content="x")
    store.upsert(scope="p", category="c", title="b", content="y")
    st = store.stats()
    assert st["active"] == 2 and set(st["scopes"]) == {"global", "p"}
