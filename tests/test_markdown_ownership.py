"""A synchronization run only owns the unchanged copy of the same generated artifact."""

from pathlib import Path

import pytest

from context_hub.markdown_sync import MarkdownSync, _render_doc
from context_hub.models import now_ms
from context_hub.store import HubStore

NOTE = "# Notes from the owner\nAn independent note must survive.\n"
PROJECT = "lotus"
DAY = "2026-10-22"


@pytest.fixture
def hub(tmp_path):
    store = HubStore(tmp_path / "hub")
    response = store.ingest_event(
        dict(
            source="notes.fixture",
            kind="note",
            t_start=now_ms() - 5000,
            actor="self",
            content={"title": "Paper", "text": "Pick a shade of green for the paper."},
            privacy={"tier": "shareable"},
            project=PROJECT,
            provenance={"connector": "fixture", "source_id": "record"},
        ),
        write_l0=False,
        sync_md=False,
    )
    ep = response["episode_id"]
    raw = response["event"]["id"]
    store.commit_curation_batch(
        dict(
            curator_agent="fixture",
            memories=[
                dict(
                    title="Favourite colour",
                    body="Use the darker green",
                    project=PROJECT,
                    kind="fact",
                    evidence_ids=[raw],
                )
            ],
        ),
        sync_md=False,
    )
    store.sync_markdown_for_day(DAY)
    store.sync_markdown_for_episode(ep)
    store.sync_markdown_memory_layer(refresh_projects=True)
    try:
        yield store, ep, raw
    finally:
        store.close()


def _path(store, ep, kind):
    rel = {
        "episode": store.get_episode(ep)["markdown_path"],
        "project": f"projects/{PROJECT}.md",
        "index": "MEMORY.md",
        "daily": f"daily/{DAY}.md",
        "category": "memories/facts.md",
    }[kind]
    return Path(rel)


@pytest.mark.parametrize("kind", ["episode", "project", "daily", "index", "category"])
@pytest.mark.parametrize("mode", ["independent", "edited", "legacy", "wrong_header"])
def test_refresh_preserves_owner_files_and_reports_only_real_writes(hub, kind, mode):
    store, ep, _ = hub
    relative = _path(store, ep, kind)
    path = store.markdown.root / relative
    generated = path.read_text()
    assert generated.startswith("---")
    # Confirm a second clean sync still works before simulating a user edit.
    assert store.sync_markdown_for_episode(ep)
    assert store.sync_markdown_for_day(DAY)
    assert "MEMORY.md" in store.sync_markdown_memory_layer(refresh_projects=True)
    if mode == "edited":
        old = path.read_text() + NOTE
    elif mode == "legacy":
        old = "".join(
            line for line in path.read_text().splitlines(keepends=True)
            if not line.startswith(("raw_memory_sha256:", "raw_memory_format:"))
        ) + NOTE
    elif mode == "wrong_header":
        old = "---\ntype: project\nproject: unrelated\n---\n" + NOTE
    else:
        old = NOTE
    path.write_text(old)
    for _ in range(3):
        written = store.sync_markdown_memory_layer(refresh_projects=True)
        refreshed = [store.sync_markdown_for_episode(ep), store.sync_markdown_for_day(DAY)]
        assert path.read_text() == old
        assert relative.as_posix() not in written + refreshed
        assert all(written)
    if kind in {"category", "project"}:
        assert relative.as_posix() not in (store.markdown.root / "MEMORY.md").read_text()
    if kind == "episode":
        assert not store.get_episode(ep)["markdown_path"]


def test_withdrawal_does_not_delete_hand_edited_episode_or_refresh_its_owner_notes(hub):
    store, ep, raw = hub
    paths = [store.markdown.root / _path(store, ep, k) for k in ("episode", "project", "category")]
    for p in paths:
        p.write_text(p.read_text() + NOTE)
    assert store.delete_raw(raw)
    for p in paths:
        assert p.read_text().endswith(NOTE)
    index = store.markdown.read_file("MEMORY.md")
    assert "memories/facts.md" not in index
    assert "projects/lotus.md" not in index
    assert "Use the darker green" not in index


def test_project_slug_collision_never_relabels_or_links_the_first_project(tmp_path):
    md = MarkdownSync(tmp_path)
    first, second = "paper.studio", "paper-studio"
    entry = md.write_project(first, [], [], [])
    assert entry and (tmp_path / entry).is_file()
    content = md.read_file(entry)
    assert not md.write_project(second, [], [], [])
    assert md.read_file(entry) == content
    md.write_memory_index(
        projects=[
            dict(
                project=second,
                event_count=1,
                episode_count=1,
                pending_curation=0,
                active_decisions=0,
            )
        ],
        active_decisions=[],
        memories=[],
        pending_curation=0,
        generated_at_ms=now_ms(),
    )
    assert entry not in md.read_file("MEMORY.md")


def test_legacy_project_headers_alone_cannot_authorize_refresh(tmp_path):
    md = MarkdownSync(tmp_path)
    p = tmp_path / "projects/lotus.md"
    p.parent.mkdir()
    p.write_text(_render_doc(dict(type="project", project=PROJECT), NOTE))
    assert not md.write_project(PROJECT, [], [], [])
    assert NOTE.strip() in p.read_text()
    p.write_text(
        _render_doc(
            dict(type="project", project=PROJECT, active_decisions=0, episodes=1, memories=0),
            "# 项目档案 · lotus\n\n## 当前生效决策\n\n## 近期情景（Episodes）",
        )
    )
    original = p.read_bytes()
    assert not md.write_project(PROJECT, [], [], [])
    assert not md.matches_generated(Path("projects/lotus.md"), "project", project=PROJECT)
    assert p.read_bytes() == original


def test_untracked_wiki_card_and_concurrent_editor_are_preserved(tmp_path, monkeypatch):
    from context_hub import markdown_sync
    from context_hub.wiki_v6 import safe_write_wiki_card

    card = tmp_path / "card.md"
    card.write_text(NOTE)
    for _ in range(3):
        assert safe_write_wiki_card(card, "refresh")["conflict_preserved"]
        assert card.read_text() == NOTE
    card.unlink()
    sha = safe_write_wiki_card(card, "generated")["new_sha256"]
    original = markdown_sync.os.fsync

    def midway(fd):
        original(fd)
        card.write_text(NOTE)

    monkeypatch.setattr(markdown_sync.os, "fsync", midway)
    assert safe_write_wiki_card(card, "refresh", expected_base_sha256=sha)["conflict_preserved"]
    assert card.read_text() == NOTE


def test_index_integrity_covers_capped_output_and_rejects_manual_body_change(tmp_path):
    md = MarkdownSync(tmp_path)
    many = [
        dict(id=f"mem_{i}", kind="fact", title="Lotus" * 520, body="green" * 500) for i in range(25)
    ]

    def sync():
        return md.write_memory_index(
            projects=[],
            active_decisions=[],
            memories=many,
            pending_curation=0,
            generated_at_ms=now_ms(),
        )

    p = tmp_path / "MEMORY.md"
    assert sync() and sync()
    assert len(p.read_bytes()) <= 24000 and len(p.read_text().splitlines()) <= 200
    original = p.read_text()
    p.write_text(original.replace("Lotus", "Iris", 1))
    assert not sync()
    assert "Iris" in p.read_text()


@pytest.mark.parametrize("exists", [True, False])
def test_save_from_an_editor_during_sync_wins(tmp_path, monkeypatch, exists):
    from context_hub import markdown_sync

    md = MarkdownSync(tmp_path)
    if exists:
        assert md.write_project(PROJECT, [], [], [])
    target = tmp_path / "projects/lotus.md"
    original = markdown_sync.os.fsync

    def midway(fd):
        original(fd)
        target.write_text(NOTE)

    monkeypatch.setattr(markdown_sync.os, "fsync", midway)
    assert not md.write_project(PROJECT, [], [], [])
    assert target.read_text() == NOTE
    assert not list(target.parent.glob(".md-*"))


def test_long_note_detects_edits_beyond_the_yaml_buffer(tmp_path):
    md = MarkdownSync(tmp_path)
    data = [
        dict(id="mem_big", kind="fact", privacy_tier="shareable", body="蓝" * 30000, title="Large")
    ]
    assert "memories/facts.md" in md.write_memory_views(data)
    p = tmp_path / "memories/facts.md"
    assert md.matches_generated(Path("memories/facts.md"), "memory_view", category="facts")
    p.write_text(p.read_text() + NOTE)
    assert "memories/facts.md" not in md.write_memory_views(data)
    assert p.read_text().endswith(NOTE)


def test_links_to_hand_edited_or_redirected_paths_are_not_exported(hub, tmp_path):
    store, ep, _ = hub
    path = store.markdown.root / _path(store, ep, "episode")
    path.write_text(path.read_text() + NOTE)
    assert store.get_episode(ep)["markdown_path"]
    assert not store.get_episode(ep, agent=True)["markdown_path"]
    redirected = store.markdown.root / "projects" / "renamed.md"
    redirected.symlink_to(path)
    assert "projects/renamed.md" not in [x["path"] for x in store.markdown.list_files()]
    with pytest.raises(FileNotFoundError):
        store.markdown.read_file("projects/renamed.md")
    with pytest.raises(FileNotFoundError):
        store.markdown.read_file("projects/../MEMORY.md")
    assert path.read_text().endswith(NOTE)


def test_removed_checksum_does_not_make_an_edited_note_a_legacy_export(tmp_path):
    md = MarkdownSync(tmp_path)
    assert md.write_project(PROJECT, [], [], [])
    path = tmp_path / "projects/lotus.md"
    stripped = "\n".join(
        line for line in path.read_text().splitlines() if "raw_memory_sha256" not in line
    )
    path.write_text(stripped + "\n" + NOTE)
    assert not md.write_project(PROJECT, [], [], [])
    assert path.read_text().endswith(NOTE)
