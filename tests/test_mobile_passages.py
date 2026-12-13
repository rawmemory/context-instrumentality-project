"""A search for an item number must survive the unicode61 tokenizer's Han boundaries."""

import sqlite3
from contextlib import closing

from context_hub.mobile_export import _build_mobile_fts_sqlite


def test_numbers_next_to_han_text_keep_exact_search_boundaries(tmp_path):
    docs = [
        dict(
            id=str(i),
            title="变更",
            body=text,
            doc_type="memory",
            source="memory",
            evidence_ids=[f"ev_{i}"],
            updated_at=i,
        )
        for i, text in enumerate(
            [
                "请把Nimbus1的反馈发给同事",
                "请把Nimbus11的问题留到下次开会",
                "REC-22周三交付",
                "REc-221周四交付",
                "只有中文",
                "要送交CodeX99A客户的样品",
                "先处理REC_223紧急问题",
            ]
        )
    ]
    db = tmp_path / "mobile_fts.sqlite"
    _build_mobile_fts_sqlite(db, docs, [])
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
        for token, want in [("Nimbus1", "0"), ("REC-22", "2"), ("codex99a", "5"), ("REC_223", "6")]:
            got = conn.execute(
                "SELECT id FROM docs_fts WHERE docs_fts MATCH ?", (f'"{token}"',)
            ).fetchall()
            assert got == [(want,)]
        assert (
            conn.execute("SELECT body FROM docs WHERE id = '2'").fetchone()[0] == "REC-22周三交付"
        )
