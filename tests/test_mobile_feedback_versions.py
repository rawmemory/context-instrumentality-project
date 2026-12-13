"""Mobile feedback must match the content the owner actually saw."""

import hashlib
import json

import pytest

from context_hub.mobile_export import export_mobile_snapshot, process_mobile_feedback_queues
from context_hub.models import now_ms
from context_hub.store import HubStore


@pytest.fixture()
def hub(tmp_path):
    store = HubStore(tmp_path / "hub")
    try:
        yield store
    finally:
        store.close()


def task(hub, name="样品"):
    return hub.remember_from_agent(
        title=f"交付{name}",
        kind="commitment",
        body=f"周三送{name}",
        source_quote=f"我周三会把{name}送到车间。",
    )["memory"]


def export(hub, tmp_path):
    folder = tmp_path / "phone"
    export_mobile_snapshot(hub, folder)
    data = json.loads((folder / "memory_v2.json").read_text())
    return {c["id"]: c for c in data["commitments"]}


def enqueue(root, folder, key, **data):
    path = root / folder / (key + ".json")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False))
    return path


def toggle(root, key, item, when, completed=True, **overrides):
    data = dict(
        ack_id=key,
        memory_id=item["id"],
        created_at_ms=when,
        completed=completed,
        target_version=item.get("target_version", "0" * 64),
    )
    return enqueue(root, "commitment_acks", key, **(data | overrides))


@pytest.mark.parametrize("change", ["reword", "evidence", "decay", "other", "unbound", "revert"])
def test_queued_toggle_cannot_complete_another_revision_or_target(hub, tmp_path, change):
    source = task(hub)
    other = task(hub, "清单")
    root = tmp_path / "bridge"
    key = source["id"]
    prior = export(hub, tmp_path)[key]
    if change in {"reword", "revert"}:
        for body in ["周四交接"] if change == "reword" else ["周四交接", prior["body"]]:
            hub.save_manual_memory(
                dict(
                    id=key,
                    kind="commitment",
                    title=source["title"],
                    body=body,
                    evidence_ids=source["evidence_ids"],
                )
            )
    if change == "evidence":
        with hub._tx(True) as c:
            c.execute(
                "UPDATE raw_events SET revision=revision+1 WHERE id=?", (source["evidence_ids"][0],)
            )
    if change == "decay":
        with hub._tx(True) as c:
            c.execute("UPDATE memories SET decayed=1 WHERE id=?", (key,))
    when = now_ms()
    if change == "unbound":
        enqueue(
            root,
            "commitment_acks",
            "old",
            ack_id="old",
            memory_id=key,
            created_at_ms=when,
            completed=True,
        )
    else:
        toggle(root, "old", prior, when, memory_id=other["id"] if change == "other" else key)
    report = process_mobile_feedback_queues(hub, root)
    assert report["commitments_acked"] == 0
    assert report["commitments_ignored"] == 1
    assert all("completed" not in m["tags"] for m in hub.list_memories())
    if change in {"reword", "evidence", "revert"}:
        fresh = export(hub, tmp_path)[key]
        assert fresh["target_version"] != prior["target_version"]
        toggle(root, "fresh", fresh, when + 1)
        assert process_mobile_feedback_queues(hub, root)["commitments_acked"] == 1


def test_rapid_opposite_toggles_survive_reordered_delivery_and_mac_restart(hub, tmp_path):
    key = task(hub)["id"]
    root = tmp_path / "bridge"
    initial = export(hub, tmp_path)[key]
    base = initial["target_version"]
    assert len(base) == 64
    t = now_ms()
    toggle(root, "a", initial, t)
    assert process_mobile_feedback_queues(hub, root)["commitments_acked"] == 1
    fresh = export(hub, tmp_path)[key]
    assert fresh["completed"] and fresh["target_version"] == base
    assert fresh["applied_at_ms"] == t
    toggle(root, "b", initial, t + 2, completed=False)
    toggle(root, "c", initial, t + 1)
    other = HubStore(tmp_path / "hub")
    try:
        result = process_mobile_feedback_queues(other, root)
        assert result["commitments_acked"] == result["commitments_ignored"] == 1
        newest = export(other, tmp_path)[key]
        assert not newest["completed"] and newest["applied_at_ms"] == t + 2
        toggle(root, "b", initial, t + 2, completed=False)
        assert process_mobile_feedback_queues(other, root)["commitments_acked"] == 0
    finally:
        other.close()


def test_empty_or_bogus_versions_are_never_applied(hub, tmp_path):
    item = task(hub)
    for i, bad in enumerate([None, 42, {}, "", "G" * 64, "x" * 2048]):
        toggle(tmp_path, f"bad{i}", item, now_ms(), target_version=bad)
    report = process_mobile_feedback_queues(hub, tmp_path)
    assert report["quarantined_malformed"] == 6 and not report["commitments_acked"]


def test_long_remember_keeps_the_end_and_receipt_is_bound_to_exact_bytes(hub, tmp_path):
    root = tmp_path / "bridge"
    text = "工作备忘。" * 501 + "最后交付日期改在周五。"
    fields = dict(title="周五", body=text, source_quote=text, request_id="rem-probe")
    path = enqueue(root, "remember_queue", "rem-probe", **fields)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    report = process_mobile_feedback_queues(hub, root)
    assert report["remembered"] == 1
    (saved,) = hub.list_memories()
    assert saved["body"] == text
    assert hub.get_raw(saved["evidence_ids"][0])["body_text"] == text
    receipt = root / "remember_receipts" / path.name
    ack = json.loads(receipt.read_text())
    assert ack["request_sha256"] == digest and text not in receipt.read_text()
    receipt.unlink()
    enqueue(root, "remember_queue", "rem-probe", **fields)
    assert process_mobile_feedback_queues(hub, root)["remember_duplicates_skipped"] == 1
    assert json.loads(receipt.read_text())["request_sha256"] == digest
    before = receipt.read_bytes()
    enqueue(root, "remember_queue", "rem-probe", **(fields | {"body": "another note"}))
    assert process_mobile_feedback_queues(hub, root)["remember_conflicts"] == 1
    assert receipt.read_bytes() == before
    assert len(hub.list_memories()) == 1
    assert (root / "remember_queue/failed/rem-probe.json").exists()


def test_oversize_mobile_notes_are_not_silently_cut_or_acknowledged(hub, tmp_path):
    path = enqueue(
        tmp_path, "remember_queue", "long", body="x" * 32_001, source_quote="source", title="note"
    )
    report = process_mobile_feedback_queues(hub, tmp_path)
    assert report["quarantined_malformed"] == 1 and not report["remembered"]
    assert not hub.list_memories()
    assert not (tmp_path / "remember_receipts" / path.name).exists()
    with hub._tx(False) as c:
        assert c.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == 0


def test_old_or_duplicate_request_cannot_overwrite_newer_checkmark(hub, tmp_path):
    item = task(hub)
    key = item["id"]
    when = now_ms()
    old = export(hub, tmp_path)[key]
    for ack, at, state, applied in (
        ("b", when, True, 1),
        ("a", when, False, 0),
        ("c", when, False, 1),
        ("b", when + 1, True, 0),
    ):
        toggle(tmp_path, ack, old, at, completed=state)
        assert process_mobile_feedback_queues(hub, tmp_path)["commitments_acked"] == applied
    latest = export(hub, tmp_path)[key]
    assert latest["applied_ack_id"] == "c" and not latest["completed"]
    with hub._tx(True) as conn:
        conn.execute(
            "UPDATE raw_events SET revision=revision+1 WHERE id=?", (item["evidence_ids"][0],)
        )
    new = export(hub, tmp_path)[key]
    assert new["applied_at_ms"] == 0 and new["target_version"] != old["target_version"]
    toggle(tmp_path, "d", old, when + 2)
    assert process_mobile_feedback_queues(hub, tmp_path)["commitments_ignored"] == 1
    toggle(tmp_path, "e", new, when - 1)
    assert process_mobile_feedback_queues(hub, tmp_path)["commitments_acked"] == 1
    assert export(hub, tmp_path)[key]["completed"]


def test_receipt_write_failure_replays_only_identical_bytes(hub, tmp_path, monkeypatch):
    from context_hub import mobile_feedback

    def fail(*args, **kwargs):
        raise OSError("simulated unavailable bridge")

    path = enqueue(
        tmp_path, "remember_queue", "retry", title="工作", body="已交付", source_quote="已交付"
    )
    with monkeypatch.context() as patch:
        patch.setattr(mobile_feedback, "atomic_write_json", fail)
        failed = process_mobile_feedback_queues(hub, tmp_path)
        assert not failed["ok"] and path.exists() and len(hub.list_memories()) == 1
    assert process_mobile_feedback_queues(hub, tmp_path)["remember_duplicates_skipped"] == 1
    assert not path.exists() and len(hub.list_memories()) == 1
    assert (tmp_path / "remember_receipts" / path.name).exists()


def test_legacy_id_only_receipt_has_no_authority_to_confirm_different_note(hub, tmp_path):
    with hub._tx(True) as conn:
        conn.execute("INSERT INTO mobile_receipts VALUES ('remember', 'a', 20, 'a')")
    path = enqueue(
        tmp_path, "remember_queue", "a", title="工作", body="未交付", source_quote="未交付"
    )
    assert process_mobile_feedback_queues(hub, tmp_path)["remember_conflicts"] == 1
    assert not (tmp_path / "remember_receipts" / path.name).exists()
    assert not hub.list_memories()
