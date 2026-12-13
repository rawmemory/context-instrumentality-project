"""Follow a single generated offline Watch handoff into a disposable Hub.

Input must be a local PhoneReloadBackgroundHandoffProbe --speech run. No
microphone, default inbox, personal Hub, external API, or cloud upload is used.
Only aggregate diagnostics go to stdout. Run with assertions enabled.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from context_collectors.audio import AudioCollector, AudioPaths
from context_collectors.audio.asr import SenseVoiceASR
from context_collectors.runtime import DirectHubSink, HubCheckpointStore, StandaloneCheckpointStore
from context_hub.mcp_server import build_mcp_server, execute_expand
from context_hub.mobile_export import export_mobile_snapshot
from context_hub.models import PrivacyRuleIn
from context_hub.store import HubStore, HubStoreError

CALLSIGNS = (
    "红色书包",
    "图书馆借书",
    "雨伞和水杯",
    "食堂吃饭",
    "练习钢琴",
    "家里打电话",
    "绿色苹果",
)


def read(path: Path) -> dict:
    assert path.is_file() and path.resolve() == path and path.stat().st_size < 100_000
    return json.loads(path.read_bytes())


def digest(folder: Path, name: str) -> str:
    assert name and Path(name).name == name
    path = folder / name
    assert path.resolve() == path and path.is_file() and path.stat().st_size < 10_000_000
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_handoff(run: Path) -> tuple[dict, Path, dict]:
    assert run.name.startswith("phone-reload-handoff-probe-")
    report = read(run / "report.json")
    assert report["status"] == "passed" and report["caseCount"] == 5 and not report["failures"]
    root = run / "fixtures/watch_speech_continuity"
    assert root.resolve() == root and not any(p.is_symlink() for p in root.rglob("*"))
    summary = read(root / "continuity.json")
    assert summary["audioSeconds"] == 377 and summary["frames"] == 377 * 16000
    assert summary["durableReceipts"] == 7 and summary["confirmedByCloud"] == 0

    def index(directory: str, field: str) -> dict:
        rows = [read(f) for f in (root / directory).glob("*.json")]
        items = {r[field].lower(): r for r in rows}
        assert len(rows) == len(items) == 7
        return items

    watch = index("watch/manifests", "id")
    assert watch == index("phone-repo/manifests", "id")
    ack = index("watch/acknowledgements", "segmentID")
    assert ack == index("phone-repo/receipts", "segmentID") and set(watch) == set(ack)
    src = root / "icloud-container/Documents/Recordings"
    files = list(src.glob("*/*.json"))
    assert len(files) == 7
    cloud = {}
    for path in files:
        meta = read(path)
        key = meta["id"]
        part = watch[key]
        assert not meta.get("transcript") and not path.with_suffix(".txt").exists()
        assert meta["sessionID"] == part["sessionID"].lower()
        assert all(part[k] == meta[k] for k in ("sequence", "startedAt", "endedAt"))
        assert part["byteCount"] == meta["originalByteCount"] == ack[key]["byteCount"]
        assert part["sha256"] == meta["sourceSHA256"] == ack[key]["sha256"]
        for folder in ("phone-repo", "watch"):
            assert digest(root / folder / "segments", part["fileName"]) == part["sha256"]
        assert digest(path.parent, meta["fileName"]) == meta["sha256"]
        cloud[key] = meta
    assert set(watch) == set(cloud)
    return summary, src, cloud


def import_audio(hub: HubStore, src: Path, models: Path, tmp: Path, result: dict) -> list:
    hub.upsert_privacy_rule(
        PrivacyRuleIn(scope="source", match_value="voice", default_tier="local_only", priority=0)
    )
    sink = DirectHubSink(hub)
    cursors = HubCheckpointStore(hub)
    paths = AudioPaths(icloud_recordings_dirs=[src], models_dir=models)
    empty = AudioCollector(paths, asr_mode="existing_only").sync(sink, cursors)
    assert not empty.created and not cursors.get_all("audio") and not empty.skipped_errors
    with hub._tx(False) as db:
        assert db.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == 0
    result.update(no_asr_created=empty.created)
    started = time.monotonic()
    audio = AudioCollector(paths, transcriber=SenseVoiceASR(models, num_threads=2))
    first = audio.sync(sink, cursors)
    result.update(asr_import_s=round(time.monotonic() - started, 3), new=first.created)
    assert first.created == 7 and not first.skipped_errors
    again = audio.sync(sink, cursors)
    assert again.sources_unchanged == 7 and not (
        again.created or again.updated or again.skipped_errors
    )
    result.update(repeated=again.created, unchanged=again.sources_unchanged)
    replay = audio.sync(sink, StandaloneCheckpointStore(tmp / "fresh.db"))
    assert replay.existing == 7 and not (replay.created or replay.updated or replay.skipped_errors)
    result.update(restored_existing=replay.existing, restored_new=replay.created)
    with hub._tx(False) as db:
        rows = db.execute(
            "SELECT * FROM raw_events WHERE source='voice' AND deleted=0 ORDER BY t_start"
        ).fetchall()
    assert len(rows) == 7 and all(r["privacy_tier"] == "local_only" for r in rows)
    return rows


def verify_transcripts(rows: list, cloud: dict) -> list[str]:
    quotes = []
    for i, row in enumerate(rows):
        meta = cloud[row["source_id"]]
        event = json.loads(row["event_json"])
        ctx = event["context"]
        assert row["t_start"] == meta["startedAt"] and row["t_end"] == meta["endedAt"]
        assert ctx["sequence"] == i == meta["sequence"] and ctx["session_id"] == meta["sessionID"]
        assert (
            ctx["source_device"] == "apple_watch"
            and ctx["recording_group_id"].lower() == meta["recordingGroupID"]
        )
        assert ctx["audio_sha256"] == meta["sha256"] and ctx["audio_bytes"] == meta["byteCount"]
        assert (
            ctx["source_audio_sha256"] == meta["sourceSHA256"]
            and ctx["source_audio_bytes"] == meta["originalByteCount"]
        )
        assert (
            ctx["audio_verification"] == "sha256_verified"
            and ctx["source_audio_verification"] == "manifest_only"
        )
        assert ctx["transcript_status"] == "machine_asr"
        spans = event["content"]["spans"]
        assert all(s["abs_start_ms"] == row["t_start"] + round(s["start"] * 1000) for s in spans)
        assert all(0 <= s["start"] < s["end"] <= ctx["duration_seconds"] + 0.25 for s in spans)
        quotes.append(spans[0]["text"])
        assert quotes[-1] in row["body_text"]
    assert CALLSIGNS[0] in quotes[0] and CALLSIGNS[-1] in quotes[-1]
    return quotes


async def verify_access(hub, src, tmp, rows, cloud, quotes, result):
    mobile = tmp / "mobile"
    server = build_mcp_server(hub, profile="compact")

    async def recall(query):
        return str(await server.call_tool("recall_memory", {"query": query, "max_tokens": 1000}))

    async def hidden():
        for row, quote, tag in zip(rows, quotes, CALLSIGNS, strict=True):
            try:
                execute_expand(hub, item_id=row["id"])
            except HubStoreError as exc:
                assert exc.status in (403, 404)
            else:
                raise AssertionError("Private evidence was exposed")
            response = await recall(tag)
            assert quote not in response and row["id"] not in response
        export_mobile_snapshot(hub, mobile)
        for path in mobile.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                assert all(row["id"].encode() not in data for row in rows)
        return len(rows)

    result["private_blocked"] = await hidden()
    for row in rows:
        hub.update_raw_privacy(row["id"], "shareable")
    started = time.monotonic()
    for row, quote, tag in zip(rows, quotes, CALLSIGNS, strict=True):
        key = row["id"]
        meta = cloud[row["source_id"]]
        memory = hub.remember_from_agent(
            title="合成录音测试 " + tag, body=quote, kind="fact", evidence_ids=[key]
        )["memory"]
        assert memory["id"] in await recall(tag)
        assert key in str(await server.call_tool("expand_evidence", {"id": memory["id"]}))
        raw = str(await server.call_tool("expand_evidence", {"id": key}))
        assert quote in raw and meta["id"] in raw and str(meta["startedAt"]) in raw
        assert "manifest_only" in raw and "sha256_verified" in raw
        assert meta["sourceSHA256"] in raw and meta["sha256"] in raw
    result.update(mcp_exact=len(rows), memory_mcp_s=round(time.monotonic() - started, 3))
    export_mobile_snapshot(hub, mobile)
    days = [read(p) for p in (mobile / "timeline").glob("*.json")]
    moments = {
        m["evidence_id"]: m for day in days for scene in day["scenes"] for m in scene["moments"]
    }
    assert len(moments) == len(rows)
    for row in rows:
        moment = moments[row["id"]]
        assert moment["verbatim_quote"] and moment["verbatim_quote"] in row["body_text"]
        assert moment["audio_anchor"]["segment_id"] == row["source_id"]
        assert (src.parent / moment["audio_anchor"]["relative_path"]).is_file()
    result.update(mobile_citations=len(moments))
    for row in rows:
        hub.update_raw_privacy(row["id"], "local_only")
    assert not hub.list_memories(agent=True)
    result["withdrawn_blocked"] = await hidden()


def no_network(event, args):
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.bind"}:
        raise PermissionError("Offline replay only")


def main() -> None:
    if not __debug__:
        raise SystemExit("Run without Python optimization so every check executes")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", type=Path, required=True, help="Generated probe directory containing report.json"
    )
    parser.add_argument(
        "--models", type=Path, required=True, help="Local SenseVoice and Silero model directory"
    )
    args = parser.parse_args()
    sys.addaudithook(no_network)
    os.umask(0o077)
    summary, src, cloud = verify_handoff(args.run.resolve(strict=True))
    result = dict(swift=summary, verified_originals=len(cloud))
    models = args.models.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="synthetic-recording-") as folder:
        tmp = Path(folder).resolve()
        os.environ.update(
            HOME=str(tmp), CONTEXT_HUB_DATA_DIR=str(tmp / "hub"), XDG_DATA_HOME=str(tmp / "data")
        )
        hub = HubStore(tmp / "hub")
        try:
            rows = import_audio(hub, src, models, tmp, result)
            quotes = verify_transcripts(rows, cloud)
            result.update(
                hub_source_receipts=len(rows), transcribed=len(quotes), first_ok=True, last_ok=True
            )
            asyncio.run(verify_access(hub, src, tmp, rows, cloud, quotes, result))
        finally:
            hub.close()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
