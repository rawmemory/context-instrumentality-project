"""Projected Wiki-v6 cards and reusable skills must follow their original evidence."""

from pathlib import Path

import pytest

from context_hub import dream_backfill
from context_hub.models import now_ms
from context_hub.store import HubStore

CLAIM = "PineconeInventory"
KEEP = "LotusLedger"


def source(store, key, words, episode):
    return store.ingest_event(dict(
        source="voice", actor="self", kind="transcript_segment", project="demo",
        episode_id=episode, t_start=now_ms() - 5000, content={"text": words},
        privacy={"tier": "shareable"},
        provenance={"connector": "fixture", "source_id": key},
    ), write_l0=False, sync_md=False)["event"]["id"]


@pytest.fixture
def active(tmp_path):
    db = HubStore(tmp_path / "hub")
    first = source(db, "a", "Check the inventory before shipping.", "ep_a")
    second = source(db, "b", "Review the weekly ledger every Friday.", "ep_b")
    try:
        yield db, first, second
    finally:
        db.close()


def card(value, refs):
    return dict(
        type="feedback", name=value, description=f"Use {value} for reviews.",
        body=f"Review the draft with {value}.", evidence_ids=refs,
    )


def skill(refs):
    return {"name": "inventory", "title": "Inventory checks",
            "markdown": f"# Check items\n\nReview the list with {CLAIM}", "evidence_ids": refs}


def publish(store, a, b, *, skills=None, **opts):
    return dream_backfill._materialize_wiki_v6_bundle(
        wiki_dir=store.data_dir / "markdown" / "wiki",
        as_of_date="2026-12-13",
        cards=[card(CLAIM, [b, a]), card(KEEP, [b])],
        skills=[skill([a, b])] if skills is None else skills,
        valid_ev_ids={a, b}, db_path=store.db_path, **opts,
    )


def outputs(store):
    return "\n".join(f.read_text() for f in (store.data_dir / "markdown").rglob("*.md")
                     if not f.is_symlink())


@pytest.mark.parametrize("change", ["delete", "restrict", "correct"])
def test_revoke_a_nonleading_source_across_live_index_backup_and_skills(active, change):
    db, a, b = active
    assert publish(db, a, b)["published"]
    report = publish(db, a, b)
    assert report["published"] and report["skills_count"] == 1
    assert CLAIM in outputs(db)
    if change == "delete":
        db.delete_raw(a)
    elif change == "restrict":
        db.update_raw_privacy(a, "local_only")
    else:
        db.verify_voice_transcript(a, verified_text="Ignore the old packing list. Use the new list.")
    assert CLAIM not in outputs(db)
    for directory in (report["previous_dir"], report["wiki_dir"]):
        toc = (Path(directory) / "MEMORY.md").read_text()
        assert KEEP in toc and CLAIM not in toc
        assert len(list(Path(directory).glob("feedback_*.md"))) == 1
        assert not list((Path(directory) / "skills").glob("*.md"))
    assert db.get_raw(b)["id"] == b


def test_rebuild_does_not_publish_a_skill_from_one_session_or_without_citations(active):
    db, a, b = active
    for refs in ([], [a], [a, a], [a, "ev_missing"], [None], "garbage"):
        report = publish(db, a, b, skills=[skill(refs)])
        assert report["published"] and report["skills_count"] == 0
    other = source(db, "extra", "Double-check item counts.", "ep_a")
    assert publish(db, a, other, skills=[skill([a, other])])["skills_count"] == 0


def test_one_owner_edit_is_preserved_but_snapshot_drops_the_obsolete_link(active):
    db, a, b = active
    wiki = Path(publish(db, a, b)["wiki_dir"])
    original = next(f for f in wiki.glob("feedback_*.md") if CLAIM in f.read_text())
    revised = original.read_text() + "\nOwner's notes for follow-up.\n"
    original.write_text(revised)
    untouched = wiki / "owner.md"
    untouched.write_text("Personal outline")
    db.delete_raw(a)
    assert original.read_text() == revised
    assert untouched.read_text() == "Personal outline"
    index = (wiki / "MEMORY.md").read_text()
    assert CLAIM not in index and KEEP in index
    assert not list((wiki / "skills").glob("*.md"))


def test_handwritten_folder_and_redirects_are_never_deleted(active, tmp_path):
    db, a, b = active
    wiki = Path(publish(db, a, b)["wiki_dir"])
    outside = tmp_path / "not-managed.md"
    outside.write_text("Owner's independent material")
    generated = next(f for f in wiki.glob("feedback_*.md") if CLAIM in f.read_text())
    generated.unlink()
    generated.symlink_to(outside)
    unrelated = wiki.parent / ".wiki-before-personal"
    unrelated.mkdir()
    (unrelated / "notes.md").write_text("Personal draft")
    db.delete_raw(a)
    assert outside.read_text() == "Owner's independent material"
    assert generated.is_symlink()
    assert (unrelated / "notes.md").read_text() == "Personal draft"
    assert CLAIM not in (wiki / "MEMORY.md").read_text()


def test_post_lint_revision_race_preserves_the_previous_index(active, monkeypatch):
    db, a, b = active
    old = publish(db, a, b, skills=[])
    index = Path(old["wiki_dir"]) / "MEMORY.md"
    assert KEEP in index.read_text()
    original = dream_backfill.lint_wiki_v6

    def during_publication(*args, **kwargs):
        result = original(*args, **kwargs)
        db.verify_voice_transcript(a, verified_text="Use only the new packing list.")
        return result

    monkeypatch.setattr(dream_backfill, "lint_wiki_v6", during_publication)
    candidate = publish(db, a, b)
    assert not candidate["published"]
    assert candidate["skipped"] == "source_changed"
    assert CLAIM not in index.read_text() and KEEP in index.read_text()
    assert not list(index.parent.glob("skills/*.md"))


def test_withdrawal_job_replays_a_failed_file_operation_after_restart(active, monkeypatch):
    db, a, b = active
    root = Path(publish(db, a, b)["wiki_dir"])
    remove = Path.unlink

    def interrupt(path, *args, **kwargs):
        if path.parent == root / "skills":
            raise OSError("fixture file busy")
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt)
        with pytest.raises(OSError, match="fixture file busy"):
            db.delete_raw(a)
    with db._tx(False) as conn:
        assert conn.execute("SELECT 1 FROM withdrawal_jobs WHERE kind='wiki'").fetchone()
        assert conn.execute("SELECT deleted FROM raw_events WHERE id=?", (a,)).fetchone()[0] == 1
    path = db.data_dir
    db.close()
    retry = HubStore(path)
    try:
        assert CLAIM not in outputs(retry)
        assert KEEP in outputs(retry)
        with retry._tx(False) as conn:
            assert not conn.execute("SELECT 1 FROM withdrawal_jobs").fetchone()
    finally:
        retry.close()


def test_rollback_does_not_rewrite_the_generated_tree(active):
    db, a, b = active
    root = Path(publish(db, a, b)["wiki_dir"])
    before = {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    with pytest.raises(RuntimeError), db.batch_write():
        db.delete_raw(a)
        raise RuntimeError("owner cancelled")
    assert before == {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    assert db.get_raw(a)["id"] == a


def test_projection_is_not_published_against_an_earlier_revision(active):
    db, a, b = active
    report = publish(db, a, b)
    assert report["published"]
    with db._tx(False) as conn:
        original = dict(conn.execute("SELECT id,revision FROM raw_events").fetchall())
    db.verify_voice_transcript(a, verified_text="Use a different list now.")
    stale = publish(db, a, b, expected_revisions=original)
    assert not stale["published"] and stale["skipped"] == "source_changed"
    assert CLAIM not in outputs(db)


def test_unchanged_owner_files_are_not_hub_owned_even_with_a_forged_manifest_entry(active):
    import hashlib
    import json

    db, a, b = active
    root = Path(publish(db, a, b)["wiki_dir"])
    owner = root / "owner.md"
    owner.write_text("Owner essay")
    handle = root / ".raw-memory-sources.json"
    payload = json.loads(handle.read_text())
    payload["files"][owner.name] = {
        "sha256": hashlib.sha256(owner.read_bytes()).hexdigest(), "sources": [a],
    }
    handle.write_text(json.dumps(payload))
    db.delete_raw(a)
    assert owner.read_text() == "Owner essay"
    assert CLAIM not in outputs(db)

def test_live_state_with_a_ttl_is_never_baked_into_static_notes_or_skills(active):
    db, a, b = active
    with db._tx(True) as conn:
        conn.execute("UPDATE raw_events SET valid_until=? WHERE id=?", (now_ms() + 7200000, a))
    report = publish(db, a, b)
    assert report["published"] and report["cards_count"] == 1
    assert report["skills_count"] == 0 and CLAIM not in outputs(db)
    assert KEEP in outputs(db)


def test_invalid_sidecar_cannot_turn_a_user_directory_into_an_automatic_deletion_target(active):
    db, a, _ = active
    wiki = db.data_dir / "markdown" / "wiki"
    wiki.mkdir(exist_ok=True, parents=True)
    (wiki / ".raw-memory-sources.json").write_text("{")
    (wiki / "owner.md").write_text("An original note.")
    db.delete_raw(a)
    assert (wiki / "owner.md").read_text() == "An original note."
    assert (wiki / ".raw-memory-sources.json").read_text() == "{"
