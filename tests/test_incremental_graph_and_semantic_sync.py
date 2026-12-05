"""Tests for REC-91: incremental entity_edges sync, privacy/delete cascades, and CLI backfill."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from context_hub import cli as hub_cli
from context_hub.models import CurationBatchIn, MemoryCurationIn, RawEventIn
from context_hub.store import HubStore


def _make_raw(
    source_id: str,
    *,
    text: str,
    title: str = "Note",
    privacy: str = "shareable",
    t_start: int = 1_795_000_000_000,
) -> RawEventIn:
    return RawEventIn(
        source="ai_chat",
        kind="message",
        t_start=t_start,
        actor="self",
        project="proj-alpha",
        content={"title": title, "text": text},
        provenance={"connector": "test-sync", "source_id": source_id},
        privacy={"tier": privacy},
    )


def test_incremental_entity_edges_ingest_and_privacy_delete_cascades(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    try:
        res_pub = store.ingest_event(
            _make_raw(
                "s1",
                text="PhoenixKernel uses SQLite WAL and Rust FFI bindings for indexing.",
                privacy="shareable",
            ),
            write_l0=False,
        )
        res_priv = store.ingest_event(
            _make_raw(
                "s2",
                text="SecretVaultToken rotation happens offline with QuantumHardwareKey.",
                privacy="local_only",
            ),
            write_l0=False,
        )
        rid_pub = res_pub["event"]["id"]
        rid_priv = res_priv["event"]["id"]

        with store._tx(False) as conn:
            pub_ents = [
                r[0]
                for r in conn.execute(
                    "SELECT entity FROM entity_edges WHERE item_kind='raw' AND item_id=?",
                    (rid_pub,),
                ).fetchall()
            ]
            priv_ents = conn.execute(
                "SELECT COUNT(*) FROM entity_edges WHERE item_kind='raw' AND item_id=?",
                (rid_priv,),
            ).fetchone()[0]
        assert "phoenixkernel" in pub_ents
        assert priv_ents == 0

        # Flipping shareable -> local_only purges entity_edges
        store.update_raw_privacy(rid_pub, "local_only")
        with store._tx(False) as conn:
            after_restrict = conn.execute(
                "SELECT COUNT(*) FROM entity_edges WHERE item_kind='raw' AND item_id=?",
                (rid_pub,),
            ).fetchone()[0]
        assert after_restrict == 0

        # Restoring local_only -> shareable restores entity_edges cleanly
        store.update_raw_privacy(rid_pub, "shareable")
        with store._tx(False) as conn:
            after_restore = [
                r[0]
                for r in conn.execute(
                    "SELECT entity FROM entity_edges WHERE item_kind='raw' AND item_id=?",
                    (rid_pub,),
                ).fetchall()
            ]
        assert "phoenixkernel" in after_restore

        # Curated memory gets incremental entity_edges and cleans up on delete_memory
        cur = store.commit_curation_batch(
            CurationBatchIn(
                curator_agent="test-curator",
                memories=[
                    MemoryCurationIn(
                        title="Architecture Choice",
                        body="Adopted PhoenixKernel with SQLite WAL.",
                        kind="fact",
                        project="proj-alpha",
                        evidence_ids=[rid_pub],
                    )
                ],
            )
        )
        mem_id = cur["committed"]["memories"][0]
        with store._tx(False) as conn:
            mem_edges = [
                r[0]
                for r in conn.execute(
                    "SELECT entity FROM entity_edges WHERE item_kind='memory' AND item_id=?",
                    (mem_id,),
                ).fetchall()
            ]
        assert "phoenixkernel" in mem_edges

        store.delete_memory(mem_id)
        with store._tx(False) as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM entity_edges WHERE item_kind='memory' AND item_id=?",
                    (mem_id,),
                ).fetchone()[0]
                == 0
            )

        store.delete_raw(rid_pub)
        with store._tx(False) as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM entity_edges WHERE item_kind='raw' AND item_id=?",
                    (rid_pub,),
                ).fetchone()[0]
                == 0
            )
    finally:
        store.close()


def test_index_entity_graph_incremental_and_cli_backfill(tmp_path: Path, capsys) -> None:
    store = HubStore(tmp_path)
    try:
        r1 = store.ingest_event(
            _make_raw("i1", text="ApolloRouter connects Obsidian notes and GitHub commits."),
            write_l0=False,
        )["event"]["id"]
        _ = store.ingest_event(
            _make_raw(
                "i2",
                text="ApolloRouter also indexes local terminal clips cleanly.",
                t_start=1_795_000_005_000,
            ),
            write_l0=False,
        )["event"]["id"]
        # Simulate pre-existing rows missing entity_edges (legacy backfill scenario)
        with store._tx(True) as conn:
            conn.execute("DELETE FROM entity_edges")

        stats1 = store.index_entity_graph(kinds=("raw", "memory"), agent=True, incremental=True)
        assert stats1["indexed_items"] == 2
        assert stats1["added_edges"] > 0

        # Second incremental run is a no-op
        stats2 = store.index_entity_graph(kinds=("raw", "memory"), agent=True, incremental=True)
        assert stats2["indexed_items"] == 0
        assert stats2["added_edges"] == 0
        assert stats2["total_edges"] == stats1["total_edges"]

        # CLI index-graph works idempotently and --force rebuilds cleanly
        rc = hub_cli.main(["--data-dir", str(tmp_path), "index-graph"])
        assert rc == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["indexed_items"] == 0
        assert out1["total_edges"] == stats1["total_edges"]

        rc_force = hub_cli.main(["--data-dir", str(tmp_path), "index-graph", "--force"])
        assert rc_force == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["indexed_items"] == 2
        assert out2["total_edges"] == stats1["total_edges"]

        # Verify 2-hop bridge lookup surfaces r1 (co-connecting Obsidian + ApolloRouter across docs)
        hits = store.graph_bridge_search("What connects Obsidian?", ["ApolloRouter workflow notes"])
        assert hits and hits[0][0] == r1
    finally:
        store.close()


def test_index_semantic_excludes_local_only_and_cleans_on_privacy_change(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    store = HubStore(tmp_path)
    try:
        rid_pub = store.ingest_event(
            _make_raw("sem-pub", text="Public architectural decision about FTS5 chunks."),
            write_l0=False,
        )["event"]["id"]
        rid_priv = store.ingest_event(
            _make_raw(
                "sem-priv",
                text="Secret local_only bank detail never meant for vectors.",
                privacy="local_only",
            ),
            write_l0=False,
        )["event"]["id"]
        with store._tx(False) as conn:
            ep_priv_id = conn.execute(
                "SELECT episode_id FROM raw_events WHERE id=?", (rid_priv,)
            ).fetchone()[0]

        def _fake_embed(texts: list[str], *, model_name: str = "fake", batch_size: int = 64):
            arr = np.ones((len(texts), 4), dtype=np.float32) * 0.5
            return arr

        with (
            patch("context_hub.semantic.semantic_available", return_value=True),
            patch("context_hub.semantic.embed_texts_direct", side_effect=_fake_embed),
        ):
            res = store.index_semantic(kinds=("raw", "episode", "memory"), agent=True)
            assert res["status"] == "ok"
            assert res["indexed"]["raw"] == 1

            with store._tx(False) as conn:
                raw_vec_ids = {
                    r[0]
                    for r in conn.execute(
                        "SELECT item_id FROM semantic_vectors WHERE item_kind='raw'"
                    ).fetchall()
                }
                ep_vec_ids = {
                    r[0]
                    for r in conn.execute(
                        "SELECT item_id FROM semantic_vectors WHERE item_kind='episode'"
                    ).fetchall()
                }
            assert rid_pub in raw_vec_ids
            assert rid_priv not in raw_vec_ids
            assert ep_priv_id not in ep_vec_ids

            # Marking rid_pub local_only immediately removes its semantic vector
            store.update_raw_privacy(rid_pub, "local_only")
            with store._tx(False) as conn:
                rem = conn.execute(
                    "SELECT COUNT(*) FROM semantic_vectors WHERE item_kind='raw' AND item_id=?",
                    (rid_pub,),
                ).fetchone()[0]
            assert rem == 0
    finally:
        store.close()
