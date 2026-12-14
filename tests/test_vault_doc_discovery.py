"""Comprehensive end-to-end tests for REC-254: Local Document-Image Discovery & Controlled Vault Import."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import struct
import subprocess
import zlib
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import _render_workbench_html, create_workbench_app
from context_hub.mcp_server import build_mcp_server
from context_hub.models import Privacy, Provenance, RawEventIn, now_ms
from context_hub.store import HubStore
from context_vault import (
    VaultStore,
    build_vault_mcp_server,
    discover_document_candidates,
    execute_vault_read,
    import_discovered_candidates,
    read_verified_regular_file,
)
from context_vault import cli as vault_cli

# ---------------------------------------------------------------------------
# Synthetic valid document binary builders (ZERO real photos or personal data)
# ---------------------------------------------------------------------------


def _make_jpeg_bytes(width: int = 800, height: int = 500, *, min_size: int = 16_000, salt: bytes = b"a") -> bytes:
    """Build a valid JPEG with SOF0 dimensions and >= min_size bytes using a COM comment segment."""
    soi = b"\xff\xd8"
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHBBBB", 11, 8, height, width, 1, 1, 0x11, 0)
    sos_and_eoi = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x00\xff\xd9"
    base_len = len(soi) + len(app0) + len(sof0) + len(sos_and_eoi)
    pad_len = max(16, min_size - base_len)
    # JPEG COM segment payload max 65533 bytes
    payload = (salt * ((pad_len // max(1, len(salt))) + 1))[:pad_len]
    com = b"\xff\xfe" + struct.pack(">H", len(payload) + 2) + payload
    return soi + app0 + com + sof0 + sos_and_eoi


def _make_png_bytes(width: int = 640, height: int = 420, *, min_size: int = 16_000, salt: bytes = b"p") -> bytes:
    """Build a valid decodable PNG with >= min_size bytes using an uncompressed/padded tEXt chunk."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + (b"\xd8\xe2\xf0" * width)
    idat = zlib.compress(row * height, level=6)
    head = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
    tail = _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    pad_needed = max(0, min_size - len(head) - len(tail))
    extra = b""
    if pad_needed > 0:
        pat = (salt * ((pad_needed // max(1, len(salt))) + 1))[:pad_needed]
        extra = _chunk(b"tEXt", b"SyntheticPad\x00" + pat)
    return head + extra + tail


def _make_webp_bytes(width: int = 720, height: int = 480, *, min_size: int = 16_000, salt: bytes = b"w") -> bytes:
    w_m1 = (width - 1).to_bytes(3, "little")
    h_m1 = (height - 1).to_bytes(3, "little")
    vp8x_payload = b"\x00\x00\x00\x00" + w_m1 + h_m1
    pad_len = max(16, min_size - 40)
    if pad_len % 2 == 1:
        pad_len += 1
    pad_data = (salt * ((pad_len // max(1, len(salt))) + 1))[:pad_len]
    body = (
        b"WEBP"
        + b"VP8X"
        + struct.pack("<I", len(vp8x_payload))
        + vp8x_payload
        + b"JUNK"
        + struct.pack("<I", len(pad_data))
        + pad_data
    )
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _make_heic_bytes(width: int = 1024, height: int = 768, *, min_size: int = 16_000, salt: bytes = b"h") -> bytes:
    ftyp_payload = b"heic" + struct.pack(">I", 0) + b"mif1heic"
    ftyp = struct.pack(">I", 8 + len(ftyp_payload)) + b"ftyp" + ftyp_payload
    ispe_payload = struct.pack(">III", 0, width, height)
    ispe = struct.pack(">I", 8 + len(ispe_payload)) + b"ispe" + ispe_payload
    pad_len = max(16, min_size - len(ftyp) - len(ispe) - 8)
    free_payload = (salt * ((pad_len // max(1, len(salt))) + 1))[:pad_len]
    free_box = struct.pack(">I", 8 + len(free_payload)) + b"free" + free_payload
    return ftyp + ispe + free_box


def _make_pdf_bytes(*, min_size: int = 15_000, salt: bytes = b"d") -> bytes:
    header = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n"
    footer = b"\n%%EOF\n"
    pad_len = max(32, min_size - len(header) - len(footer))
    comment = b"%" + (salt * ((pad_len // max(1, len(salt))) + 1))[:pad_len]
    return header + comment + footer


def _make_png_bomb_header(width: int, height: int, *, min_size: int = 16_000) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    crc = zlib.crc32(b"IHDR" + ihdr) & 0xFFFFFFFF
    head = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + struct.pack(">I", crc)
    return head + (b"\x00" * max(0, min_size - len(head)))


def _find_jsdom_node_modules() -> Path | None:
    repo_root = Path(__file__).resolve().parents[1]
    direct = repo_root / "extensions" / "browser" / "node_modules"
    if (direct / "jsdom").exists():
        return direct
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            common_git = Path(res.stdout.strip())
            if not common_git.is_absolute():
                common_git = (repo_root / common_git).resolve()
            cand = common_git.parent / "extensions" / "browser" / "node_modules"
            if (cand / "jsdom").exists():
                return cand
    except Exception:
        pass
    return None


def _setup_sandbox_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """Create an isolated fake HOME + HubStore data_dir inside tmp_path so OS /tmp blocks stay strict."""
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    data_dir = fake_home / ".local" / "share" / "context-hub-v2"
    data_dir.mkdir(parents=True, exist_ok=True)
    vault_dir = data_dir / "vault"
    return fake_home, data_dir, vault_dir


# ---------------------------------------------------------------------------
# 1. Multi-source history discovery, classification, dedup & zero prose leak
# ---------------------------------------------------------------------------


def test_history_discovery_multisource_classification_dedup_and_no_prose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs_dir = fake_home / "My Scans"
    docs_dir.mkdir(parents=True)

    # Synthetic files covering all slots & formats
    id_front_p = docs_dir / "身份证人像面_demo.jpg"
    id_front_p.write_bytes(_make_jpeg_bytes(900, 560, salt=b"front"))

    # Generic camera filename paired ONLY with context "身份证反面"
    id_back_p = docs_dir / "IMG_4821.jpg"
    id_back_p.write_bytes(_make_jpeg_bytes(880, 550, salt=b"back"))

    # Quoted path with spaces
    lic_copy_p = docs_dir / "营业执照 副本 2026.png"
    lic_copy_p.write_bytes(_make_png_bytes(700, 960, salt=b"copy"))

    # Duplicate copy of lic_copy_p at another path (same SHA-256 -> must dedupe & merge!)
    lic_copy_dup = fake_home / "Downloads" / "company_license_copy_dup.png"
    lic_copy_dup.parent.mkdir(parents=True)
    lic_copy_dup.write_bytes(lic_copy_p.read_bytes())

    # PDF exempt from raster pixel dims, referenced via file:// URL
    lic_orig_pdf = docs_dir / "营业执照正本.pdf"
    lic_orig_pdf.write_bytes(_make_pdf_bytes(salt=b"origpdf"))

    # Escaped-space path for passport WebP
    pass_dir = fake_home / "Travel Docs"
    pass_dir.mkdir(parents=True)
    passport_p = pass_dir / "passport_bio_scan.webp"
    passport_p.write_bytes(_make_webp_bytes(800, 600, salt=b"pass"))

    # HEIC handheld ID + stamped license
    handheld_p = docs_dir / "手持身份证_认证.heic"
    handheld_p.write_bytes(_make_heic_bytes(1200, 900, salt=b"hand"))

    stamped_p = docs_dir / "营业执照_盖章复印件.png"
    stamped_p.write_bytes(_make_png_bytes(600, 800, salt=b"stamp"))

    # Random non-document screenshot (MUST NOT be returned when query=None!)
    random_shot = docs_dir / "Screenshot_2026_dashboard.png"
    random_shot.write_bytes(_make_png_bytes(1280, 720, salt=b"shot"))

    # Non-standard contract PDF (only returned when explicit custom query matches!)
    contract_pdf = docs_dir / "office_lease_contract_2026.pdf"
    contract_pdf.write_bytes(_make_pdf_bytes(salt=b"lease"))

    store = HubStore(data_dir)
    ts = now_ms()
    secret_chat_phrase = "SUPER_PRIVATE_SURROUNDING_CHAT_PROSE_NEVER_LEAK_9912"

    try:
        # 1) ai_chat: generic IMG_4821.jpg with surrounding chat text mentioning 身份证反面
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 60_000,
                actor="user",
                content={
                    "title": "实名认证材料",
                    "text": f"{secret_chat_phrase} 请帮我把这张身份证反面上传: \"{id_back_p}\" 以及 \"{id_front_p}\"",
                },
                provenance=Provenance(connector="ai_chat", source_id="disc-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        # 2) clipboard: quoted path with spaces + escaped-space passport path
        esc_passport = str(passport_p).replace(" ", "\\ ")
        store.ingest_event(
            RawEventIn(
                source="clipboard",
                kind="copy",
                t_start=ts - 50_000,
                actor="self",
                content={
                    "title": "Copied paths",
                    "text": f'"{lic_copy_p}"\n{esc_passport}',
                },
                provenance=Provenance(connector="clip", source_id="disc-2"),
                privacy=Privacy(tier="shareable"),
            )
        )
        # 3) notes.obsidian: file:// URL with percent-encoded Chinese & spaces + duplicate path in event_json
        file_url = "file://" + quote(str(lic_orig_pdf), safe="/")
        store.ingest_event(
            RawEventIn(
                source="notes.obsidian",
                kind="note",
                t_start=ts - 40_000,
                actor="self",
                content={
                    "title": "公司证照索引",
                    "text": f"正本链接: {file_url}\n无关截图: \"{random_shot}\"\n合同: \"{contract_pdf}\"",
                },
                context={
                    "attachments": [str(lic_copy_dup), str(handheld_p), str(stamped_p)],
                },
                provenance=Provenance(connector="obsidian", source_id="disc-3", locator=file_url),
                privacy=Privacy(tier="shareable"),
            )
        )
    finally:
        store.close()

    res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        include_common_dirs=False,
        shareable_only=True,
        limit=20,
        home=fake_home,
    )
    assert res["ok"] is True
    assert res["scanned_history"] is True
    assert res["shareable_only"] is True

    by_slot = {c["suggested_slot"]: c for c in res["candidates"]}
    assert {
        "id_front",
        "id_back",
        "id_handheld",
        "license_original",
        "license_copy",
        "license_stamped",
        "passport_bio",
    } <= set(by_slot.keys())

    # Random screenshot & unrelated contract must NOT appear in default query-less discovery
    all_names = {c["filename"] for c in res["candidates"]}
    assert random_shot.name not in all_names
    assert contract_pdf.name not in all_names

    # Generic IMG_4821.jpg accurately classified as id_back from context with ZERO personal chat prose!
    back_c = by_slot["id_back"]
    assert back_c["filename"] == "IMG_4821.jpg"
    assert back_c["suggested_record_kind"] == "identity_doc"
    assert "context:id_back" in back_c["matched_signals"]
    assert "magic:image/jpeg" in back_c["matched_signals"]
    assert "source:ai_chat" in back_c["matched_signals"]

    # Zero surrounding chat prose or raw binary bytes anywhere in serialized discovery output!
    dumped = json.dumps(res, ensure_ascii=False)
    assert secret_chat_phrase not in dumped
    assert "实名认证材料" not in dumped
    for c in res["candidates"]:
        for sig in c["matched_signals"]:
            assert ":" in sig
            prefix = sig.split(":", 1)[0]
            assert prefix in {"filename", "parent", "context", "query_match", "magic", "source"}

    # SHA-256 deduplication merged clipboard + notes.obsidian sources for license_copy!
    lic_c = by_slot["license_copy"]
    assert lic_c["file_sha256"] == hashlib.sha256(lic_copy_p.read_bytes()).hexdigest()
    assert {"clipboard", "notes.obsidian"} <= set(lic_c["sources"])
    assert len(lic_c["evidence_event_ids"]) == 2
    assert lic_c["suggested_record_kind"] == "business_license"

    # PDF exempt from pixel dims
    pdf_c = by_slot["license_original"]
    assert pdf_c["mime_type"] == "application/pdf"
    assert pdf_c["width"] is None and pdf_c["height"] is None

    # Passport & HEIC validated
    assert by_slot["passport_bio"]["suggested_record_kind"] == "passport"
    assert by_slot["passport_bio"]["mime_type"] == "image/webp"
    assert by_slot["id_handheld"]["mime_type"] == "image/heic"
    assert by_slot["license_stamped"]["suggested_record_kind"] == "business_license"

    # Custom query finds non-standard contract PDF without surfacing unrelated files
    q_res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        query="contract",
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert [c["filename"] for c in q_res["candidates"]] == [contract_pdf.name]
    assert "query_match:filename" in q_res["candidates"][0]["matched_signals"]

    # Slot filter narrows strictly to requested slot
    slot_res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        slot="passport_bio",
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert [c["suggested_slot"] for c in slot_res["candidates"]] == ["passport_bio"]


# ---------------------------------------------------------------------------
# 2. Strict privacy tier isolation (`shareable_only=True` blocks local_only & deleted)
# ---------------------------------------------------------------------------


def test_strict_privacy_isolation_shareable_only_vs_owner_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)

    pub_id = docs / "public_id_front.jpg"
    pub_id.write_bytes(_make_jpeg_bytes(640, 400, salt=b"pub"))

    priv_id = docs / "private_local_only_id_back.jpg"
    priv_id.write_bytes(_make_jpeg_bytes(640, 400, salt=b"priv"))

    redacted_id = docs / "redacted_passport_bio.jpg"
    redacted_id.write_bytes(_make_jpeg_bytes(640, 400, salt=b"red"))

    deleted_id = docs / "deleted_license_original.jpg"
    deleted_id.write_bytes(_make_jpeg_bytes(640, 400, salt=b"del"))

    store = HubStore(data_dir)
    ts = now_ms()
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 4000,
                actor="user",
                content={"title": "pub", "text": str(pub_id)},
                provenance=Provenance(connector="ai_chat", source_id="priv-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="im.private",
                kind="message",
                t_start=ts - 3000,
                actor="peer",
                content={"title": "priv", "text": str(priv_id)},
                provenance=Provenance(connector="im_priv", source_id="priv-2"),
                privacy=Privacy(tier="local_only"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="clipboard",
                kind="copy",
                t_start=ts - 2000,
                actor="self",
                content={"title": "redacted", "text": str(redacted_id)},
                provenance=Provenance(connector="clip", source_id="priv-3"),
                privacy=Privacy(tier="redacted"),
            )
        )
        del_ev = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 1000,
                actor="user",
                content={"title": "del", "text": str(deleted_id)},
                provenance=Provenance(connector="ai_chat", source_id="priv-4"),
                privacy=Privacy(tier="shareable"),
            )
        )
        # Soft-delete the 4th event
        with store._tx(True) as conn:
            conn.execute("UPDATE raw_events SET deleted = 1 WHERE id = ?", (del_ev["event"]["id"],))
    finally:
        store.close()

    # shareable_only=True MUST return ONLY `privacy_tier = 'shareable' AND deleted = 0`
    res_agent = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert [c["filename"] for c in res_agent["candidates"]] == [pub_id.name]

    # Owner mode (`shareable_only=False`) sees shareable + local_only + redacted, STILL excludes deleted=1
    res_owner = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        shareable_only=False,
        home=fake_home,
    )
    names_owner = {c["filename"] for c in res_owner["candidates"]}
    assert {pub_id.name, priv_id.name, redacted_id.name} == names_owner
    assert deleted_id.name not in names_owner


# ---------------------------------------------------------------------------
# 3. Security defenses: symlinks, vault self-scan, excluded dirs, spoofed/tiny/bomb files, Workbench auth/tokens
# ---------------------------------------------------------------------------


def test_security_symlinks_excluded_dirs_and_malicious_payloads_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    dl = fake_home / "Downloads"
    dl.mkdir(parents=True)

    # 1. Legitimate candidate in ~/Downloads (for common-dirs walk)
    good_doc = dl / "营业执照正本_valid.jpg"
    good_doc.write_bytes(_make_jpeg_bytes(800, 600, salt=b"good"))

    # 2. Direct file symlink & symlinked directory
    real_outside = fake_home / "secret_store" / "real_id_front.jpg"
    real_outside.parent.mkdir(parents=True)
    real_outside.write_bytes(_make_jpeg_bytes(800, 600, salt=b"real"))
    sym_file = dl / "symlink_id_front.jpg"
    sym_file.symlink_to(real_outside)

    sym_dir = dl / "symlink_subdir"
    sym_dir.symlink_to(real_outside.parent)

    # 3. Files inside vault_dir (blobs/ and ephemeral_deliveries/)
    (vault_dir / "blobs").mkdir(parents=True, exist_ok=True)
    vault_self_img = vault_dir / "blobs" / "id_front_leak.jpg"
    vault_self_img.write_bytes(_make_jpeg_bytes(800, 600, salt=b"vself"))

    # 4. Files inside excluded code/cache directories + deep depth (> max_depth=3)
    for bad_dir_name in (".git", "node_modules", ".venv", "dist", "build", ".pytest_cache"):
        bd = dl / bad_dir_name
        bd.mkdir(parents=True)
        (bd / f"id_front_{bad_dir_name}.jpg").write_bytes(_make_jpeg_bytes(800, 600, salt=bad_dir_name.encode()))

    deep_dir = dl / "a" / "b" / "c" / "d"
    deep_dir.mkdir(parents=True)
    deep_img = deep_dir / "deep_id_front.jpg"
    deep_img.write_bytes(_make_jpeg_bytes(800, 600, salt=b"deep"))

    # 5. File outside fake_home directly under tmp_path (/private/tmp/... outside HOME -> blocked!)
    outside_tmp_img = tmp_path / "outside_tmp_id_front.jpg"
    outside_tmp_img.write_bytes(_make_jpeg_bytes(800, 600, salt=b"otmp"))

    # 6. Spoofed SVG/HTML disguised as .jpg, tiny file (< 12 KB), tiny dimensions (< 200x200), decompression bomb
    spoof_svg = dl / "id_front_spoof.jpg"
    spoof_svg.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>" + b" " * 16_000)

    spoof_html = dl / "license_copy_spoof.png"
    spoof_html.write_bytes(b"<!doctype html><html><script>pwn()</script></html>" + b" " * 16_000)

    tiny_bytes_img = dl / "id_front_tiny_bytes.jpg"
    tiny_bytes_img.write_bytes(_make_jpeg_bytes(800, 600, min_size=500, salt=b"tiny"))  # < 12 KB

    tiny_dims_img = dl / "id_front_tiny_dims.png"
    tiny_dims_img.write_bytes(_make_png_bytes(64, 64, min_size=16_000, salt=b"icon"))  # >= 12 KB but < 200x200!

    bomb_img = dl / "id_front_bomb.png"
    bomb_img.write_bytes(_make_png_bomb_header(20_000, 20_000))

    # Reference the forbidden paths in history too to confirm history scanner ALSO blocks them!
    store = HubStore(data_dir)
    ts = now_ms()
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts,
                actor="user",
                content={
                    "title": "security probe",
                    "text": "\n".join(
                        [
                            str(sym_file),
                            str(sym_dir / "real_id_front.jpg"),
                            str(vault_self_img),
                            str(outside_tmp_img),
                            str(dl / ".git" / "id_front_.git.jpg"),
                            str(spoof_svg),
                            str(spoof_html),
                            str(tiny_bytes_img),
                            str(tiny_dims_img),
                            str(bomb_img),
                        ]
                    ),
                },
                provenance=Provenance(connector="ai_chat", source_id="sec-probe-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
    finally:
        store.close()

    res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        include_common_dirs=True,
        scan_dirs=[Path("/tmp"), Path("/System"), Path("/Library"), Path("/Applications"), vault_dir],
        shareable_only=False,
        max_depth=3,
        home=fake_home,
    )
    assert res["ok"] is True
    assert [c["filename"] for c in res["candidates"]] == [good_doc.name]
    assert res["skipped_count"] >= 10
    # Forbidden roots must NEVER appear in scanned_dirs
    for sd in res["scanned_dirs"]:
        assert not sd.startswith(("/System", "/Library", "/Applications"))
        assert str(vault_dir.resolve()) not in sd

    # Direct read_verified_regular_file MUST refuse symlinks, vault_dir, and /tmp outside home
    with pytest.raises(PermissionError, match="symlink"):
        read_verified_regular_file(sym_file, vault_dir=vault_dir, home=fake_home)
    with pytest.raises(PermissionError, match="symlink"):
        read_verified_regular_file(sym_dir / "real_id_front.jpg", vault_dir=vault_dir, home=fake_home)
    with pytest.raises(PermissionError, match="inside_vault_dir"):
        read_verified_regular_file(vault_self_img, vault_dir=vault_dir, home=fake_home)
    with pytest.raises(PermissionError, match="forbidden_temp_or_var_dir"):
        read_verified_regular_file(outside_tmp_img, vault_dir=vault_dir, home=fake_home)


def test_workbench_discover_docs_owner_auth_token_binding_tamper_and_lock_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home, data_dir, _vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)
    id_front = docs / "id_front_owner.jpg"
    id_front.write_bytes(_make_jpeg_bytes(900, 600, salt=b"wb1"))
    id_back = docs / "id_back_owner.png"
    id_back.write_bytes(_make_png_bytes(900, 600, salt=b"wb2"))

    store = HubStore(data_dir)
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=now_ms(),
                actor="user",
                content={"title": "owner docs", "text": f"{id_front}\n{id_back}"},
                provenance=Provenance(connector="ai_chat", source_id="wb-1"),
                privacy=Privacy(tier="local_only"),
            )
        )
    finally:
        store.close()

    app = create_workbench_app(data_dir, enable_plugin_scheduler=False)
    owner = TestClient(app)
    agent = TestClient(app)  # Unauthenticated local agent (no cookie, no X-Vault-Owner-Token)
    pw = "wb-doc-discovery-pass-2026"

    # 1. Init Vault on owner client
    r_init = owner.post("/api/vault/init", json={"passphrase": pw})
    assert r_init.status_code == 200
    owner_tok = r_init.json()["owner_token"]
    assert owner_tok

    # 2. Unauthenticated local agent gets 403 on BOTH /discover-docs and /discover-docs/import (even while unlocked!)
    assert agent.post("/api/vault/discover-docs", json={}).status_code == 403
    assert (
        agent.post(
            "/api/vault/discover-docs/import",
            json={"candidate_token": "vdisc_forged_token_1234567890", "create_record": True},
        ).status_code
        == 403
    )

    # Browser extension origin also rejected with 403 by LocalhostSecurityMiddleware
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert owner.post("/api/vault/discover-docs", json={}, headers={"Origin": ext_origin}).status_code == 403

    # 3. Owner calls /api/vault/discover-docs -> receives server-minted candidate_tokens (including local_only history)
    r_disc = owner.post(
        "/api/vault/discover-docs",
        json={"include_common_dirs": False, "limit": 20},
        headers={"X-Vault-Owner-Token": owner_tok},
    )
    assert r_disc.status_code == 200
    disc_data = r_disc.json()
    assert disc_data["ok"] is True
    assert disc_data["shareable_only"] is False
    cands = {c["suggested_slot"]: c for c in disc_data["candidates"]}
    assert {"id_front", "id_back"} <= set(cands.keys())
    tok_front = cands["id_front"]["candidate_token"]
    tok_back = cands["id_back"]["candidate_token"]
    assert tok_front.startswith("vdisc_") and tok_back.startswith("vdisc_")

    # 4. Forged token rejected with 404
    r_forged = owner.post(
        "/api/vault/discover-docs/import",
        json={"candidate_token": "vdisc_nonexistent_forged_token", "create_record": True},
        headers={"X-Vault-Owner-Token": owner_tok},
    )
    assert r_forged.status_code == 404

    # 5. Valid owner import succeeds (and ignores any bogus client-injected `path` field!)
    r_imp = owner.post(
        "/api/vault/discover-docs/import",
        json={
            "candidate_token": tok_front,
            "create_record": True,
            "subject_id": "self",
            "slot": "id_front",
            "path": "/etc/passwd",  # Must be ignored by server!
        },
        headers={"X-Vault-Owner-Token": owner_tok},
    )
    assert r_imp.status_code == 200
    imp_j = r_imp.json()
    assert imp_j["ok"] is True
    assert imp_j["status"] == "imported"
    att = imp_j["attachment"]
    assert att["slot"] == "id_front"
    assert att["filename"] == id_front.name
    assert att["sha256"] == hashlib.sha256(id_front.read_bytes()).hexdigest()

    # Replaying the same single-use token is rejected (404)
    r_replay = owner.post(
        "/api/vault/discover-docs/import",
        json={"candidate_token": tok_front, "create_record": True},
        headers={"X-Vault-Owner-Token": owner_tok},
    )
    assert r_replay.status_code == 404

    # 6. Tampering file contents on disk between discovery and import -> rejected (SHA-256 mismatch -> 400)!
    id_back.write_bytes(_make_png_bytes(900, 600, salt=b"TAMPERED"))
    r_tamper = owner.post(
        "/api/vault/discover-docs/import",
        json={"candidate_token": tok_back, "create_record": True},
        headers={"X-Vault-Owner-Token": owner_tok},
    )
    assert r_tamper.status_code == 400
    assert "SHA-256" in r_tamper.json()["detail"]

    # 7. Locking Vault clears all minted candidate tokens immediately!
    r_disc2 = owner.post(
        "/api/vault/discover-docs",
        json={},
        headers={"X-Vault-Owner-Token": owner_tok},
    )
    assert r_disc2.status_code == 200
    c2_back = next(c for c in r_disc2.json()["candidates"] if c["suggested_slot"] == "id_back")
    tok_before_lock = c2_back["candidate_token"]
    # id_front is now marked already_in_vault=True!
    c2_front = next(c for c in r_disc2.json()["candidates"] if c["suggested_slot"] == "id_front")
    assert c2_front["already_in_vault"] is True

    assert owner.post("/api/vault/lock", json={"full_lock": False}).status_code == 200
    # While locked -> 403
    assert (
        owner.post(
            "/api/vault/discover-docs/import",
            json={"candidate_token": tok_before_lock, "create_record": True},
        ).status_code
        == 403
    )
    # Even after re-unlocking with a fresh owner_token, pre-lock token is gone (404)!
    r_reunlock = owner.post("/api/vault/unlock", json={"passphrase": pw})
    assert r_reunlock.status_code == 200
    new_owner_tok = r_reunlock.json()["owner_token"]
    assert (
        owner.post(
            "/api/vault/discover-docs/import",
            json={"candidate_token": tok_before_lock, "create_record": True},
            headers={"X-Vault-Owner-Token": new_owner_tok},
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# 4. CLI `raw-vault discover-docs` (read-only, dry-run, --import-to, --create-record, idempotency)
# ---------------------------------------------------------------------------


def test_cli_discover_docs_readonly_dry_run_import_and_idempotent_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)

    id_front = docs / "id_front_cli.jpg"
    id_front.write_bytes(_make_jpeg_bytes(800, 500, salt=b"cli1"))
    lic_orig = docs / "营业执照正本_cli.pdf"
    lic_orig.write_bytes(_make_pdf_bytes(salt=b"cli2"))
    pass_img = docs / "passport_cli.png"
    pass_img.write_bytes(_make_png_bytes(700, 500, salt=b"cli3"))
    priv_img = docs / "id_back_local_only.jpg"
    priv_img.write_bytes(_make_jpeg_bytes(800, 500, salt=b"cli4"))

    store = HubStore(data_dir)
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=now_ms() - 5000,
                actor="user",
                content={"title": "cli docs", "text": f"{id_front}\n{lic_orig}\n{pass_img}"},
                provenance=Provenance(connector="ai_chat", source_id="cli-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="im.priv",
                kind="message",
                t_start=now_ms() - 2000,
                actor="peer",
                content={"title": "priv", "text": str(priv_img)},
                provenance=Provenance(connector="im", source_id="cli-2"),
                privacy=Privacy(tier="local_only"),
            )
        )
    finally:
        store.close()

    # Clear any passphrase env var to prove read-only & --dry-run need ZERO passphrase!
    monkeypatch.delenv("RAW_VAULT_PASSPHRASE", raising=False)

    # 1. Read-only JSON discovery (zero passphrase, does NOT even create vault_dir!)
    assert not vault_dir.exists()
    rc = vault_cli.main(["--data-dir", str(data_dir), "discover-docs", "--shareable-only", "--json"])
    assert rc == 0
    assert not vault_dir.exists()
    out_ro = json.loads(capsys.readouterr().out)
    assert out_ro["ok"] is True
    assert out_ro["shareable_only"] is True
    assert {c["filename"] for c in out_ro["candidates"]} == {id_front.name, lic_orig.name, pass_img.name}
    assert priv_img.name not in {c["filename"] for c in out_ro["candidates"]}

    # 2. Read-only human table output
    rc_tbl = vault_cli.main(["--data-dir", str(data_dir), "discover-docs"])
    assert rc_tbl == 0
    tbl_out = capsys.readouterr().out
    assert "Discovered 4 of 4" in tbl_out
    assert "raw-vault discover-docs --create-record --dry-run" in tbl_out

    # 3. --dry-run works with ZERO passphrase and leaves Vault untouched!
    rc_dry = vault_cli.main(
        ["--data-dir", str(data_dir), "discover-docs", "--create-record", "--dry-run", "--json"]
    )
    assert rc_dry == 0
    assert not vault_dir.exists()
    dry_plan = json.loads(capsys.readouterr().out)
    assert dry_plan["dry_run"] is True
    assert len(dry_plan["imported"]) == 4
    assert all(it["status"] == "planned" for it in dry_plan["imported"])

    # 4. Initialize Vault and test non-interactive guard (without --yes -> exit 1!)
    pw = "cli-import-pass-2026"
    vault = VaultStore(vault_dir)
    vault.init_vault(pw)
    monkeypatch.setenv("RAW_VAULT_PASSPHRASE", pw)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    rc_no_yes = vault_cli.main(
        ["--data-dir", str(data_dir), "discover-docs", "--shareable-only", "--create-record"]
    )
    assert rc_no_yes == 1
    assert "--yes" in capsys.readouterr().err

    # 5. --import-to <record_id> --yes attaches matching slot into specific record
    custom_rec = vault.put_record(
        pw,
        kind="identity_doc",
        subject_id="self",
        label="指定身份证档案",
        secret_payload={"doc_type": "cn_id_card"},
    )
    rc_imp_to = vault_cli.main(
        [
            "--data-dir",
            str(data_dir),
            "discover-docs",
            "--slot",
            "id_front",
            "--import-to",
            custom_rec["id"],
            "--yes",
        ]
    )
    assert rc_imp_to == 0
    imp_to_res = json.loads(capsys.readouterr().out)
    assert imp_to_res["ok"] is True
    assert len(imp_to_res["imported"]) == 1
    assert imp_to_res["imported"][0]["record_id"] == custom_rec["id"]

    # 6. --create-record --yes skips id_front (already in Vault!) and creates business_license + passport records!
    rc_create = vault_cli.main(
        [
            "--data-dir",
            str(data_dir),
            "discover-docs",
            "--shareable-only",
            "--create-record",
            "--yes",
        ]
    )
    assert rc_create == 0
    create_res = json.loads(capsys.readouterr().out)
    assert create_res["ok"] is True
    assert len(create_res["skipped"]) == 1
    assert create_res["skipped"][0]["status"] == "skipped_duplicate"
    assert len(create_res["imported"]) == 2
    imported_slots = {it["slot"] for it in create_res["imported"]}
    assert imported_slots == {"license_original", "passport_bio"}

    recs = vault.list_records(subject_id="self")
    rec_labels = {r["label"] for r in recs}
    assert "营业执照" in rec_labels
    assert "护照" in rec_labels

    # 7. Idempotent 2nd run: ALL 3 shareable files are now already_in_vault -> 0 imported, 3 skipped!
    rc_second = vault_cli.main(
        [
            "--data-dir",
            str(data_dir),
            "discover-docs",
            "--shareable-only",
            "--create-record",
            "--yes",
        ]
    )
    assert rc_second == 0
    second_res = json.loads(capsys.readouterr().out)
    assert second_res["ok"] is True
    assert second_res["imported"] == []
    assert len(second_res["skipped"]) == 3
    assert all(s["status"] == "skipped_duplicate" for s in second_res["skipped"])


# ---------------------------------------------------------------------------
# 5. MCP `vault_read(discover_docs=True)` (both context_vault & context_hub MCPs)
# ---------------------------------------------------------------------------


def _call_mcp_tool_json(server, name: str, args: dict) -> dict:
    raw = asyncio.run(server.call_tool(name, args))
    # FastMCP returns (list[ContentBlock], dict) or list[ContentBlock]
    if isinstance(raw, tuple) and len(raw) == 2 and isinstance(raw[1], dict):
        return raw[1]
    blocks = raw[0] if isinstance(raw, tuple) else raw
    text = "".join(getattr(b, "text", "") for b in blocks)
    return json.loads(text)


def test_mcp_vault_read_discover_docs_in_vault_and_hub_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)

    pub_lic = docs / "business_license_copy.png"
    pub_lic.write_bytes(_make_png_bytes(800, 600, salt=b"mcp1"))
    priv_id = docs / "id_front_secret.jpg"
    priv_id.write_bytes(_make_jpeg_bytes(800, 600, salt=b"mcp2"))

    store = HubStore(data_dir)
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=now_ms() - 3000,
                actor="user",
                content={"title": "公开营业执照", "text": f"NEVER_LEAK_CHAT_TEXT {pub_lic}"},
                provenance=Provenance(connector="ai_chat", source_id="mcp-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="im.private",
                kind="message",
                t_start=now_ms() - 1000,
                actor="peer",
                content={"title": "私密身份证", "text": str(priv_id)},
                provenance=Provenance(connector="im", source_id="mcp-2"),
                privacy=Privacy(tier="local_only"),
            )
        )

        # 1. Direct execute_vault_read
        direct = execute_vault_read(vault_dir, subject="self", discover_docs=True, query="营业执照", limit=5)
        disc = direct["discovered_doc_candidates"]
        assert disc["ok"] is True
        assert disc["shareable_only"] is True
        assert [c["filename"] for c in disc["candidates"]] == [pub_lic.name]
        assert "NEVER_LEAK_CHAT_TEXT" not in json.dumps(direct, ensure_ascii=False)
        assert "raw-vault discover-docs" in direct["discover_docs_next_step"]
        assert "discover_docs=True" in direct["tier_guide"]["attachments"]

        # 2. Standalone context_vault MCP server
        vault_mcp = build_vault_mcp_server(vault_dir)
        res_v = _call_mcp_tool_json(
            vault_mcp,
            "vault_read",
            {"subject": "self", "discover_docs": True, "slot": "license_copy", "limit": 5},
        )
        assert [c["filename"] for c in res_v["discovered_doc_candidates"]["candidates"]] == [pub_lic.name]
        assert res_v["discovered_doc_candidates"]["shareable_only"] is True

        # 3. Unified context_hub MCP server (BOTH compact and full profiles!)
        for prof in ("compact", "full"):
            hub_mcp = build_mcp_server(store, profile=prof)
            res_h = _call_mcp_tool_json(
                hub_mcp,
                "vault_read",
                {"subject": "self", "discover_docs": True, "limit": 10},
            )
            cands = res_h["discovered_doc_candidates"]["candidates"]
            assert [c["filename"] for c in cands] == [pub_lic.name]
            assert priv_id.name not in json.dumps(res_h, ensure_ascii=False)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. Direct `import_discovered_candidates` slot override & label update check
# ---------------------------------------------------------------------------


def test_import_discovered_candidates_slot_override_updates_label_and_record_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home, _data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)
    scan_p = docs / "scan_001.png"
    raw = _make_png_bytes(600, 400, salt=b"ovr")
    scan_p.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()

    pw = "override-slot-pass-2026"
    vault = VaultStore(vault_dir)
    vault.init_vault(pw)

    cand = {
        "candidate_id": f"cand_{sha[:16]}",
        "path": str(scan_p),
        "filename": scan_p.name,
        "suggested_slot": "id_front",
        "suggested_record_kind": "identity_doc",
        "suggested_label": "身份证人像面",
        "file_sha256": sha,
        "already_in_vault": False,
    }
    res = import_discovered_candidates(
        vault,
        pw,
        [cand],
        create_record=True,
        slot_override="license_copy",
        access_tier="blind_only",
        home=fake_home,
    )
    assert res["ok"] is True
    att = res["imported"][0]["attachment"]
    assert att["slot"] == "license_copy"
    assert att["label"] == "营业执照副本"
    assert att["access_tier"] == "blind_only"
    recs = vault.list_records(subject_id="self")
    assert any(r["kind"] == "business_license" and r["id"] == att["record_id"] for r in recs)


# ---------------------------------------------------------------------------
# 7. JSDOM UI smoke check on `vault.js`: discovery button, import headers, lock cleanup
# ---------------------------------------------------------------------------


def test_vault_js_document_discovery_drawer_import_and_lock_cleanup_jsdom(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin, "node binary required for JSDOM UI test"
    assert jsdom_dir is not None, "jsdom package required under extensions/browser/node_modules"

    wb_html = _render_workbench_html()
    payload_path = tmp_path / "vault_disc_jsdom.json"
    payload_path.write_text(json.dumps({"html": wb_html}), encoding="utf-8")

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#vault',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.__calls = [];
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e.error || e)));
    win.addEventListener('unhandledrejection', (e) => win.__errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    win.navigator.clipboard = { writeText: async () => {} };
    let unlocked = true;
    win.fetch = async (url, init) => {
      const u = String(url);
      const method = (init && init.method) ? String(init.method).toUpperCase() : 'GET';
      const headers = (init && init.headers) ? init.headers : {};
      const body = (init && init.body && typeof init.body === 'string') ? JSON.parse(init.body) : null;
      win.__calls.push({ url: u, method, headers, body });
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj, text: async () => JSON.stringify(obj) });

      if (u === '/api/vault/discover-docs' && method === 'POST') {
        return ok({
          ok: true,
          total_candidates: 2,
          candidates: [
            {
              candidate_id: 'cand_1',
              candidate_token: 'vdisc_tok_new_0001',
              filename: 'id_front_scan.jpg',
              path: '/fake/Documents/id_front_scan.jpg',
              suggested_slot: 'id_front',
              suggested_record_kind: 'identity_doc',
              suggested_label: '身份证人像面',
              confidence: 'high',
              score: 85,
              mime_type: 'image/jpeg',
              width: 900,
              height: 600,
              byte_size: 45000,
              already_in_vault: false,
              sources: ['ai_chat'],
              matched_signals: ['filename:id_front', 'magic:image/jpeg'],
            },
            {
              candidate_id: 'cand_2',
              candidate_token: 'vdisc_tok_dup_0002',
              filename: 'license_original.pdf',
              path: '/fake/Documents/license_original.pdf',
              suggested_slot: 'license_original',
              suggested_record_kind: 'business_license',
              suggested_label: '营业执照正本',
              confidence: 'high',
              score: 90,
              mime_type: 'application/pdf',
              width: null,
              height: null,
              byte_size: 120000,
              already_in_vault: true,
              existing_attachment_id: 'vatt_existing_1',
              sources: ['clipboard'],
              matched_signals: ['filename:license_original', 'magic:application/pdf'],
            },
          ],
        });
      }
      if (u === '/api/vault/discover-docs/import' && method === 'POST') {
        return ok({
          ok: true,
          status: 'imported',
          record_id: 'vault_rec_new',
          attachment: { attachment_id: 'vatt_imp_1', slot: body.slot || 'id_front', filename: 'id_front_scan.jpg' },
        });
      }
      if (u === '/api/vault/lock' && method === 'POST') {
        unlocked = false;
        return ok({ unlocked: false });
      }
      if (u.startsWith('/api/vault/status')) {
        return ok({
          initialized: true,
          unlocked,
          owner_session_valid: unlocked,
          subjects: [{ subject_id: 'self', record_count: 1 }],
          records: [{ id: 'vault_rec_1', kind: 'identity_doc', subject_id: 'self', label: '身份证件', field_catalog: [], attachments: [] }],
          pending_requests: [],
          pending_requests_count: 0,
          blind_settings: { blind_approval_mode: 'natural_language' },
          extension_pairing: { paired: false, pending: [] },
        });
      }
      if (u.startsWith('/api/vault/autofill/')) {
        return ok({ basic_fields: {}, phones: [], emails: [], addresses: [], documents: [] });
      }
      return ok({});
    };
  },
});

setTimeout(async () => {
  const w = dom.window;
  const doc = w.document;
  w.eval('_VAULT_OWNER_TOKEN = "owner_tok_jsdom_test";');
  const stateObj = w.eval('STATE');
  stateObj.tab = 'vault';
  stateObj.vault = {
    initialized: true,
    unlocked: true,
    owner_session_valid: true,
    subjects: [{ subject_id: 'self', record_count: 1 }],
    records: [{ id: 'vault_rec_1', kind: 'identity_doc', subject_id: 'self', label: '身份证件', field_catalog: [], attachments: [] }],
    pending_requests: [],
    pending_requests_count: 0,
    blind_settings: { blind_approval_mode: 'natural_language' },
    extension_pairing: { paired: false, pending: [] },
  };
  w.renderVault();

  const discBtn = doc.querySelector('[data-v-action="discover-docs"]');
  const hasToolbarBtn = Boolean(discBtn && discBtn.textContent.includes('从历史发现证件照'));

  // Click discovery button -> calls POST /api/vault/discover-docs with X-Vault-Owner-Token
  discBtn.click();
  await new Promise(r => setTimeout(r, 80));

  const card = doc.getElementById('vaultDiscoveryCard');
  const cardText = card ? card.textContent : '';
  const hasNewRow = cardText.includes('id_front_scan.jpg') && cardText.includes('一键加密导入');
  const hasDupBadge = cardText.includes('license_original.pdf') && cardText.includes('已在 Vault');

  // Change editable slot dropdown to id_back and click 一键加密导入
  const sel = doc.querySelector('select[data-v-disc-slot="vdisc_tok_new_0001"]');
  sel.value = 'id_back';
  sel.dispatchEvent(new w.Event('change', { bubbles: true }));
  const impBtn = doc.querySelector('[data-v-action="import-discovered-doc"][data-candidate-token="vdisc_tok_new_0001"]');
  impBtn.click();
  await new Promise(r => setTimeout(r, 80));

  const discCall = w.__calls.find(c => c.url === '/api/vault/discover-docs' && c.method === 'POST');
  const impCall = w.__calls.find(c => c.url === '/api/vault/discover-docs/import' && c.method === 'POST');
  const afterImportCardText = doc.getElementById('vaultDiscoveryCard')?.textContent || '';
  const markedInVaultAfterImport = afterImportCardText.includes('已在 Vault') && !afterImportCardText.includes('一键加密导入');

  // Lock Vault -> discovery state & card MUST be cleared immediately!
  await w.vaultLock(false);
  await new Promise(r => setTimeout(r, 60));
  const cardAfterLock = doc.getElementById('vaultDiscoveryCard');
  const discBtnWhenLocked = doc.querySelector('[data-v-action="discover-docs"]');

  console.log(JSON.stringify({
    errs: w.__errs,
    hasToolbarBtn,
    hasNewRow,
    hasDupBadge,
    discHeaderTok: discCall && discCall.headers['X-Vault-Owner-Token'],
    impHeaderTok: impCall && impCall.headers['X-Vault-Owner-Token'],
    impToken: impCall && impCall.body && impCall.body.candidate_token,
    impSlot: impCall && impCall.body && impCall.body.slot,
    impCreateRec: impCall && impCall.body && impCall.body.create_record,
    markedInVaultAfterImport,
    cardClearedOnLock: cardAfterLock === null,
    btnHiddenWhenLocked: discBtnWhenLocked === null,
  }));
  process.exit(0);
}, 220);
"""

    env = {**os.environ, "NODE_PATH": str(jsdom_dir)}
    proc = subprocess.run(
        [node_bin, "-e", script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30.0,
    )
    assert proc.returncode == 0, f"JSDOM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["errs"] == [], f"Unexpected JSDOM errors: {out['errs']}"
    assert out["hasToolbarBtn"] is True
    assert out["hasNewRow"] is True
    assert out["hasDupBadge"] is True
    assert out["discHeaderTok"] == "owner_tok_jsdom_test"
    assert out["impHeaderTok"] == "owner_tok_jsdom_test"
    assert out["impToken"] == "vdisc_tok_new_0001"
    assert out["impSlot"] == "id_back"
    assert out["impCreateRec"] is True
    assert out["markedInVaultAfterImport"] is True
    assert out["cardClearedOnLock"] is True
    assert out["btnHiddenWhenLocked"] is True


# ---------------------------------------------------------------------------
# 8. Hardening regressions: FIFO non-blocking, vault.* / valid_until exclusion,
#    /etc+/usr+/dev roots, ReDoS linearity, no orphaned records, mid-scan lock race
# ---------------------------------------------------------------------------


def test_hardening_fifo_vault_source_expiry_system_roots_redos_orphan_and_midscan_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from context_vault.doc_discovery import _check_path_forbidden, _extract_paths_from_text

    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    dl = fake_home / "Downloads"
    dl.mkdir(parents=True)

    # 1. Named pipe (FIFO) MUST never block discovery or read_verified_regular_file!
    fifo_path = dl / "id_front_trap.jpg"
    os.mkfifo(fifo_path)
    t0 = time.monotonic()
    with pytest.raises(PermissionError, match="non-regular"):
        read_verified_regular_file(fifo_path, vault_dir=vault_dir, home=fake_home)
    assert time.monotonic() - t0 < 1.0

    # 2. Reserved vault / vault.* namespaces and expired valid_until rows MUST be excluded!
    valid_img = dl / "id_front_active.jpg"
    valid_img.write_bytes(_make_jpeg_bytes(800, 600, salt=b"act"))
    vault_ns_img = dl / "id_back_vault_ns.jpg"
    vault_ns_img.write_bytes(_make_jpeg_bytes(800, 600, salt=b"vns"))
    expired_img = dl / "passport_expired.jpg"
    expired_img.write_bytes(_make_jpeg_bytes(800, 600, salt=b"exp"))

    store = HubStore(data_dir)
    ts = now_ms()
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 3000,
                actor="user",
                content={"title": "active", "text": f"{valid_img}\n{fifo_path}"},
                provenance=Provenance(connector="ai_chat", source_id="hrd-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="vault.fields",
                kind="receipt",
                t_start=ts - 2000,
                actor="vault",
                content={"title": "vault row", "text": str(vault_ns_img)},
                provenance=Provenance(connector="vault", source_id="hrd-2"),
                privacy=Privacy(tier="shareable"),
            )
        )
        ev_exp = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 1000,
                actor="user",
                content={"title": "expired", "text": str(expired_img)},
                provenance=Provenance(connector="ai_chat", source_id="hrd-3"),
                privacy=Privacy(tier="shareable"),
            )
        )
        with store._tx(True) as conn:
            conn.execute("UPDATE raw_events SET valid_until = ? WHERE id = ?", (ts - 500, ev_exp["event"]["id"]))
    finally:
        store.close()

    t_disc = time.monotonic()
    res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        include_common_dirs=False,
        shareable_only=True,
        home=fake_home,
    )
    assert time.monotonic() - t_disc < 2.0
    assert [c["filename"] for c in res["candidates"]] == [valid_img.name]

    # 3. Forbidden system roots (/etc, /private/etc, /usr, /bin, /sbin, /dev, /proc, /sys) rejected
    for forbidden_p in (
        Path("/etc/id_front.jpg"),
        Path("/private/etc/id_front.jpg"),
        Path("/usr/share/id_front.jpg"),
        Path("/bin/id_front.jpg"),
        Path("/sbin/id_front.jpg"),
        Path("/dev/null.jpg"),
        Path("/proc/id_front.jpg"),
        Path("/sys/id_front.jpg"),
    ):
        assert _check_path_forbidden(forbidden_p, vault_dir=vault_dir, home_dir=fake_home) is not None

    # 4. Adversarial ReDoS inputs (escaped spaces, markdown brackets, repeated file:// — BOTH with & without .jpg) MUST run in < 50ms!
    for evil_payload, expect_empty in (
        ("/a\\ " * 5000 + "noext", True),
        ("/a\\ " * 5000 + "end.jpg", False),
        ("[" * 10000 + "](" + "/a" * 10000, True),
        ("[" * 10000 + "](" + "/a" * 10000 + " x.jpg", True),
        ("file://" * 4500, True),
        ("file://" * 4500 + " x.jpg", True),
    ):
        t_re = time.monotonic()
        extracted = _extract_paths_from_text(evil_payload, home_dir=fake_home)
        assert time.monotonic() - t_re < 0.05
        if expect_empty:
            assert extracted == []

    # 5. Tampered/failed candidate in import_discovered_candidates(create_record=True) MUST NOT create empty Vault records!
    pw = "no-orphan-pass-2026"
    vault = VaultStore(vault_dir)
    vault.init_vault(pw)
    bad_cand = {
        "candidate_id": "cand_bad",
        "path": str(valid_img),
        "filename": valid_img.name,
        "suggested_slot": "license_original",
        "suggested_record_kind": "business_license",
        "suggested_label": "营业执照正本",
        "file_sha256": "0" * 64,  # intentional mismatch!
        "already_in_vault": False,
    }
    imp_fail = import_discovered_candidates(vault, pw, [bad_cand], create_record=True, home=fake_home)
    assert imp_fail["ok"] is False
    assert len(imp_fail["errors"]) == 1
    assert vault.list_records() == []  # ZERO orphaned empty records!

    # 6. Mid-scan vault.lock() during POST /api/vault/discover-docs returns 423 and retains zero tokens
    import context_eval.workbench_channels_vault as wcv

    app = create_workbench_app(data_dir, enable_plugin_scheduler=False)
    owner = TestClient(app)
    r_un = owner.post("/api/vault/unlock", json={"passphrase": pw})
    assert r_un.status_code == 200
    tok = r_un.json()["owner_token"]

    orig_discover = wcv.discover_document_candidates

    def _locking_discover(*args, **kwargs):
        out = orig_discover(*args, **kwargs)
        owner.post("/api/vault/lock", json={"full_lock": False})
        return out

    monkeypatch.setattr(wcv, "discover_document_candidates", _locking_discover)
    r_mid = owner.post(
        "/api/vault/discover-docs",
        json={},
        headers={"X-Vault-Owner-Token": tok},
    )
    assert r_mid.status_code == 423

    # 7. P0 Regression: Mid-scan idle-timeout expiry (advancing time.monotonic past _VAULT_IDLE_TIMEOUT_SEC
    #    inside discover_document_candidates AND right inside RLock re-entry) MUST return 423 immediately, never deadlock!
    monkeypatch.setattr(wcv, "discover_document_candidates", orig_discover)
    base_clock = [10_000.0]
    monkeypatch.setattr(wcv.time, "monotonic", lambda: base_clock[0])

    r_un2 = owner.post("/api/vault/unlock", json={"passphrase": pw})
    assert r_un2.status_code == 200
    tok2 = r_un2.json()["owner_token"]

    def _idle_expiring_discover(*args, **kwargs):
        out = orig_discover(*args, **kwargs)
        base_clock[0] += 2500.0  # Exceeds _VAULT_IDLE_TIMEOUT_SEC (1800s) mid-scan!
        return out

    monkeypatch.setattr(wcv, "discover_document_candidates", _idle_expiring_discover)
    real_start = time.perf_counter()
    r_idle = owner.post(
        "/api/vault/discover-docs",
        json={},
        headers={"X-Vault-Owner-Token": tok2},
    )
    assert time.perf_counter() - real_start < 2.0
    assert r_idle.status_code == 423
    assert owner.get("/api/vault/status").json()["unlocked"] is False

    # Also test RLock re-entry directly when idle expiry fires on the INNER _is_vault_unlocked() inside `with discovery_tokens_lock:`!
    monkeypatch.setattr(wcv, "discover_document_candidates", orig_discover)
    base_clock[0] = 20_000.0
    r_un3 = owner.post("/api/vault/unlock", json={"passphrase": pw})
    assert r_un3.status_code == 200
    tok3 = r_un3.json()["owner_token"]

    post_scan_ticks = {"active": False, "calls": 0}

    def _tick_clock() -> float:
        if post_scan_ticks["active"]:
            post_scan_ticks["calls"] += 1
            # 1st call: outer _is_vault_unlocked() -> still alive
            # 2nd call: now_mono = time.monotonic() -> still alive
            # 3rd call: INNER _is_vault_unlocked() inside `with discovery_tokens_lock:` -> expired! Triggers vault.lock() -> _clear_discovery_tokens() re-entry!
            if post_scan_ticks["calls"] >= 3:
                return base_clock[0] + 2500.0
        return base_clock[0]

    def _arm_inner_expiry(*args, **kwargs):
        out = orig_discover(*args, **kwargs)
        post_scan_ticks["active"] = True
        return out

    monkeypatch.setattr(wcv.time, "monotonic", _tick_clock)
    monkeypatch.setattr(wcv, "discover_document_candidates", _arm_inner_expiry)
    real_start2 = time.perf_counter()
    r_inner_idle = owner.post(
        "/api/vault/discover-docs",
        json={},
        headers={"X-Vault-Owner-Token": tok3},
    )
    assert time.perf_counter() - real_start2 < 2.0
    assert r_inner_idle.status_code == 423
    assert post_scan_ticks["calls"] >= 3
    assert owner.get("/api/vault/status").json()["unlocked"] is False


def test_p2_long_body_context_past_2000_cli_whitespace_import_to_and_import_slot_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)

    # Generic camera filename placed PAST char 2000 in a long body_text alongside "身份证反面"
    late_img = docs / "IMG_9001.jpg"
    late_img.write_bytes(_make_jpeg_bytes(800, 600, salt=b"late"))

    store = HubStore(data_dir)
    try:
        filler = "无关记录内容。" * 400  # 2800 chars (> 2000)
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=now_ms(),
                actor="user",
                content={"title": "长对话记录", "text": f"{filler}\n这是我的身份证反面扫描件: \"{late_img}\""},
                provenance=Provenance(connector="ai_chat", source_id="p2-long-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
    finally:
        store.close()

    res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert len(res["candidates"]) == 1
    assert res["candidates"][0]["filename"] == late_img.name
    assert res["candidates"][0]["suggested_slot"] == "id_back"
    assert "context:id_back" in res["candidates"][0]["matched_signals"]

    # CLI whitespace-only --import-to "   " is treated as read-only (no crash, does not create Vault)
    rc_ws = vault_cli.main(["--data-dir", str(data_dir), "discover-docs", "--import-to", "   ", "--json"])
    assert rc_ws == 0
    assert not vault_dir.exists()
    ws_out = json.loads(capsys.readouterr().out)
    assert ws_out["ok"] is True
    assert len(ws_out["candidates"]) == 1

    # CLI --dry-run --create-record --import-slot license_copy on uninitialized Vault maps target_record_kind -> business_license!
    rc_slot_dry = vault_cli.main(
        [
            "--data-dir",
            str(data_dir),
            "discover-docs",
            "--create-record",
            "--import-slot",
            "license_copy",
            "--dry-run",
            "--json",
        ]
    )
    assert rc_slot_dry == 0
    assert not vault_dir.exists()
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["dry_run"] is True
    assert len(dry_out["imported"]) == 1
    assert dry_out["imported"][0]["slot"] == "license_copy"
    assert dry_out["imported"][0]["target_record_kind"] == "business_license"


# ---------------------------------------------------------------------------
# 9. Polish regressions: filename-over-context family ownership, ASCII word
#    boundaries, FTS5 MATERIALIZED CROSS JOIN plan, adversarial FTS5 queries,
#    and graceful LIKE fallback when `raw_fts` is missing/empty
# ---------------------------------------------------------------------------


def test_filename_family_ownership_and_ascii_word_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)

    # 1. Business license file in a multi-document chat mentioning ID front & ID back
    #    MUST keep its `business_license` family (license_original), never be hijacked to id_front!
    biz_plain = docs / "company_business_license.jpg"
    biz_plain.write_bytes(_make_jpeg_bytes(1200, 800, salt=b"bizplain"))

    # 2. Business license file in a chat mentioning BOTH "身份证正面" and "营业执照盖章复印件"
    #    MUST refine within-family to `license_stamped` and drop cross-family `context:id_front`.
    biz_stamped = docs / "营业执照_2026.jpg"
    biz_stamped.write_bytes(_make_jpeg_bytes(1200, 800, salt=b"bizstamp"))

    # 3. Generic camera file inside parent folder "营业执照" alongside cross-family "身份证反面"
    #    MUST keep parent's `business_license` family (`license_original`).
    lic_dir = docs / "营业执照"
    lic_dir.mkdir(parents=True)
    parent_owned = lic_dir / "IMG_7777.jpg"
    parent_owned.write_bytes(_make_jpeg_bytes(1000, 700, salt=b"parown"))

    # 4. Generic camera file inside parent folder "营业执照" alongside same-family "营业执照副本"
    #    MUST refine to `license_copy`.
    parent_refined = lic_dir / "IMG_7778.jpg"
    parent_refined.write_bytes(_make_jpeg_bytes(1000, 700, salt=b"parref"))

    # 5. Ordinary UI/dev screenshots whose surrounding text has substring collisions
    #    (`solid_background`, `android_backup`, `valid_frontend`, `paid back`) MUST NOT match!
    fp_shot = docs / "ui_capture_01.png"
    fp_shot.write_bytes(_make_png_bytes(900, 600, salt=b"fpshot"))

    # 6. Real ASCII filenames with underscores and trailing digits MUST still match!
    real_back = docs / "scan_id_back_01.jpg"
    real_back.write_bytes(_make_jpeg_bytes(900, 600, salt=b"realback"))
    real_pass = docs / "my_passport2026.webp"
    real_pass.write_bytes(_make_webp_bytes(900, 600, salt=b"realpass"))

    store = HubStore(data_dir)
    ts = now_ms()
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 6000,
                actor="user",
                content={
                    "title": "备案材料清单",
                    "text": f'请核对身份证正面、身份证反面和营业执照: "{biz_plain}"',
                },
                provenance=Provenance(connector="ai_chat", source_id="fam-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 5000,
                actor="user",
                content={
                    "title": "盖章执照",
                    "text": f'附上身份证正面以及营业执照盖章复印件: "{biz_stamped}"',
                },
                provenance=Provenance(connector="ai_chat", source_id="fam-2"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 4000,
                actor="user",
                content={
                    "title": "目录归属",
                    "text": f'这里先传身份证反面，原件在 "{parent_owned}"',
                },
                provenance=Provenance(connector="ai_chat", source_id="fam-3"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 3000,
                actor="user",
                content={
                    "title": "目录细化",
                    "text": f'请用这份营业执照副本: "{parent_refined}"',
                },
                provenance=Provenance(connector="ai_chat", source_id="fam-4"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 2000,
                actor="user",
                content={
                    "title": "UI styling debug",
                    "text": f'Use solid_background with android_backup and valid_frontend; paid back log: "{fp_shot}"',
                },
                provenance=Provenance(connector="ai_chat", source_id="fam-5"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 1000,
                actor="user",
                content={
                    "title": "scans",
                    "text": f'"{real_back}"\n"{real_pass}"',
                },
                provenance=Provenance(connector="ai_chat", source_id="fam-6"),
                privacy=Privacy(tier="shareable"),
            )
        )
    finally:
        store.close()

    res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        include_common_dirs=False,
        shareable_only=True,
        limit=20,
        home=fake_home,
    )
    by_name = {c["filename"]: c for c in res["candidates"]}

    # False-positive English-substring screenshot MUST be absent
    assert fp_shot.name not in by_name

    # Filename business_license beats competing context:id_front / context:id_back
    c_plain = by_name[biz_plain.name]
    assert c_plain["suggested_slot"] == "license_original"
    assert c_plain["suggested_record_kind"] == "business_license"
    assert "filename:business_license" in c_plain["matched_signals"]
    assert "context:business_license" in c_plain["matched_signals"]
    assert "context:id_front" not in c_plain["matched_signals"]
    assert "context:id_back" not in c_plain["matched_signals"]

    # Same-family context:license_stamped refines filename:business_license while dropping id_front
    c_stamped = by_name[biz_stamped.name]
    assert c_stamped["suggested_slot"] == "license_stamped"
    assert c_stamped["suggested_record_kind"] == "business_license"
    assert "context:license_stamped" in c_stamped["matched_signals"]
    assert "context:id_front" not in c_stamped["matched_signals"]

    # Parent directory family ownership + within-family refinement
    c_par_own = by_name[parent_owned.name]
    assert c_par_own["suggested_slot"] == "license_original"
    assert c_par_own["suggested_record_kind"] == "business_license"
    assert "context:id_back" not in c_par_own["matched_signals"]

    c_par_ref = by_name[parent_refined.name]
    assert c_par_ref["suggested_slot"] == "license_copy"
    assert c_par_ref["suggested_record_kind"] == "business_license"

    # Real ASCII filenames with underscores & digits still match cleanly
    assert by_name[real_back.name]["suggested_slot"] == "id_back"
    assert by_name[real_pass.name]["suggested_slot"] == "passport_bio"


def test_fts5_plan_adversarial_queries_and_graceful_fallback_without_raw_fts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from context_vault.doc_discovery import (
        _FTS_DOC_MATCH,
        _build_fts_query_terms,
        _build_history_sql,
    )

    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)

    lic_pdf = docs / "营业执照正本_archive.pdf"
    lic_pdf.write_bytes(_make_pdf_bytes(salt=b"ftslic"))
    local_only_id = docs / "id_front_private.jpg"
    local_only_id.write_bytes(_make_jpeg_bytes(900, 600, salt=b"ftspriv"))

    store = HubStore(data_dir)
    ts = now_ms()
    try:
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 2000,
                actor="user",
                content={"title": "公司证照归档", "text": f'归档路径: "{lic_pdf}"'},
                provenance=Provenance(connector="ai_chat", source_id="fts-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="im.chat",
                kind="message",
                t_start=ts - 1000,
                actor="other",
                content={"title": "私聊证件", "text": f'"{local_only_id}"'},
                provenance=Provenance(connector="im", source_id="fts-2"),
                privacy=Privacy(tier="local_only"),
            )
        )
    finally:
        store.close()

    # 1. Verify SQLite query planner drives BOTH `shareable_only=True` and `shareable_only=False`
    #    from MATERIALIZED `raw_fts` (never falls back to scanning `idx_raw_privacy_time`!)
    hub_db = data_dir / "hub.sqlite3"
    conn = sqlite3.connect(str(hub_db))
    try:
        for sh_flag in (True, False):
            sql_fts = _build_history_sql(shareable_only=sh_flag, fts_prefilter=True)
            plan_lines = [
                str(r[-1])
                for r in conn.execute("EXPLAIN QUERY PLAN " + sql_fts, (_FTS_DOC_MATCH, ts, 2500)).fetchall()
            ]
            plan_joined = "\n".join(plan_lines)
            assert "MATERIALIZE fts_hits" in plan_joined
            assert "raw_fts" in plan_joined
            assert "idx_raw_privacy_time" not in plan_joined
    finally:
        conn.close()

    # 2. Verify FTS5 query sanitizer handles adversarial operators, quotes, prefix `*` (len>=3), cap & CJK bigrams
    assert (
        _build_fts_query_terms(['foo"', "OR", "(bar*", "NOT", "^baz:1)"])
        == '"foo"* AND "or" AND "bar"* AND "not"* AND "baz"* AND "1"'
    )
    assert _build_fts_query_terms(['""***((())):::']) is None
    assert _build_fts_query_terms(["营业执照"]) == '"营业" AND "业执" AND "执照"'
    long_tok = _build_fts_query_terms(["a" * 200])
    assert long_tok == f'"{"a" * 64}"*'

    # 3. Adversarial FTS5 queries NEVER crash discovery and respect shareable_only isolation
    adv = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        query='foo" OR (bar* NOT ^baz:1)',
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert adv["ok"] is True
    assert adv["scanned_history"] is True
    assert adv["candidates"] == []

    punct = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        query='""***((()))',
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert punct["ok"] is True
    assert punct["candidates"] == []

    sh = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert [c["filename"] for c in sh["candidates"]] == [lic_pdf.name]

    # 4. Graceful fallback when `raw_fts` is empty OR completely absent (minimal/legacy DB)
    minimal_db = tmp_path / "minimal_hub.sqlite3"
    mconn = sqlite3.connect(str(minimal_db))
    try:
        mconn.execute(
            """CREATE TABLE raw_events (
                id TEXT PRIMARY KEY, source TEXT, connector TEXT, kind TEXT,
                t_start INTEGER, privacy_tier TEXT, title TEXT, body_text TEXT,
                locator TEXT, event_json TEXT, valid_until INTEGER, deleted INTEGER DEFAULT 0
            )"""
        )
        mconn.execute(
            """INSERT INTO raw_events
               (id, source, connector, kind, t_start, privacy_tier, title, body_text, locator, event_json, valid_until, deleted)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0)""",
            ("min-1", "ai_chat", "ai_chat", "turn", ts, "shareable", "归档", f'"{lic_pdf}"', "", "{}"),
        )
        mconn.commit()
    finally:
        mconn.close()

    res_no_fts = discover_document_candidates(
        vault_dir=vault_dir,
        hub_db_path=minimal_db,
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert res_no_fts["ok"] is True
    assert res_no_fts["scanned_history"] is True
    assert [c["filename"] for c in res_no_fts["candidates"]] == [lic_pdf.name]

    # Also test empty `raw_fts` table -> falls back cleanly to LIKE scan
    mconn2 = sqlite3.connect(str(minimal_db))
    try:
        mconn2.execute("CREATE VIRTUAL TABLE raw_fts USING fts5(raw_id UNINDEXED, tokens)")
        mconn2.commit()
    finally:
        mconn2.close()

    res_empty_fts = discover_document_candidates(
        vault_dir=vault_dir,
        hub_db_path=minimal_db,
        from_history=True,
        shareable_only=True,
        home=fake_home,
    )
    assert res_empty_fts["ok"] is True
    assert [c["filename"] for c in res_empty_fts["candidates"]] == [lic_pdf.name]


def test_review_regressions_locator_only_relative_vault_plurals_and_signal_symmetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from context_vault.doc_discovery import _is_relative_to

    fake_home, data_dir, vault_dir = _setup_sandbox_env(tmp_path, monkeypatch)
    docs = fake_home / "Documents"
    docs.mkdir(parents=True)

    # P1 #2: `_is_relative_to` MUST NOT treat every absolute path as inside `Path(".")` or `Path("")`!
    assert _is_relative_to(Path("/Users/alice/Documents/id_front.jpg"), Path(".")) is False
    assert _is_relative_to(Path("/Users/alice/Documents/id_front.jpg"), Path("")) is False
    assert _is_relative_to(Path("/Users/alice/Documents/id_front.jpg"), Path("/Users/alice")) is True

    # P1 #1: Events whose document path exists ONLY in `locator` or `context.attachments` (`event_json`)
    #        with neutral title/body MUST STILL be discovered when `raw_fts` is populated!
    loc_only_pdf = docs / "passport2026_locator.pdf"
    loc_only_pdf.write_bytes(_make_pdf_bytes(salt=b"loconly"))
    att_only_pdf = docs / "营业执照正本_attachment.pdf"
    att_only_pdf.write_bytes(_make_pdf_bytes(salt=b"attonly"))

    # P2 #4: Plural English folder/filename matches (`Passports`, `Business_Licenses`, `id_cards`)
    passports_dir = docs / "Passports"
    passports_dir.mkdir(parents=True)
    plural_pass = passports_dir / "passports_2026.pdf"
    plural_pass.write_bytes(_make_pdf_bytes(salt=b"plpass"))
    plural_lic_dir = docs / "Business_Licenses"
    plural_lic_dir.mkdir(parents=True)
    plural_lic = plural_lic_dir / "scan_01.jpg"
    plural_lic.write_bytes(_make_jpeg_bytes(900, 600, salt=b"pllic"))
    plural_id = docs / "id_cards_scan.pdf"
    plural_id.write_bytes(_make_pdf_bytes(salt=b"plid"))

    # P2 #5: Conflicting parent slot (`身份证反面/id_front.jpg`) MUST NOT attach `parent:id_back`
    #        and multi-event within-family refinement MUST work in BOTH event orders!
    wrong_par = docs / "身份证反面"
    wrong_par.mkdir(parents=True)
    id_front_in_back_dir = wrong_par / "id_front.jpg"
    id_front_in_back_dir.write_bytes(_make_jpeg_bytes(900, 600, salt=b"confpar"))

    multi_a = docs / "营业执照_order_a.jpg"
    multi_a.write_bytes(_make_jpeg_bytes(900, 600, salt=b"multia"))
    multi_b = docs / "营业执照_order_b.jpg"
    multi_b.write_bytes(_make_jpeg_bytes(900, 600, salt=b"multib"))

    store = HubStore(data_dir)
    ts = now_ms()
    try:
        # Neutral title/body, path ONLY in `provenance.locator`
        store.ingest_event(
            RawEventIn(
                source="notes.files",
                kind="save",
                t_start=ts - 8000,
                actor="self",
                content={"title": "Saved item", "text": "archived"},
                provenance=Provenance(
                    connector="files",
                    source_id="rev-loc-1",
                    locator="file://" + quote(str(loc_only_pdf), safe="/"),
                ),
                privacy=Privacy(tier="shareable"),
            )
        )
        # Neutral title/body, path ONLY in `context.attachments` (`event_json`)
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 7000,
                actor="user",
                content={"title": "Sent attachment", "text": "[file]"},
                context={"attachments": [str(att_only_pdf)]},
                provenance=Provenance(connector="ai_chat", source_id="rev-att-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        # Plurals + conflicting parent dir
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 6000,
                actor="user",
                content={
                    "title": "Plural and conflict",
                    "text": f'"{plural_pass}"\n"{plural_lic}"\n"{plural_id}"\n"{id_front_in_back_dir}"',
                },
                provenance=Provenance(connector="ai_chat", source_id="rev-pl-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        # Multi-event order A: older=generic, newer=specific (`license_stamped`)
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 5000,
                actor="user",
                content={"title": "A1", "text": f'普通执照: "{multi_a}"'},
                provenance=Provenance(connector="ai_chat", source_id="rev-ma-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 4000,
                actor="user",
                content={"title": "A2", "text": f'营业执照盖章复印件: "{multi_a}"'},
                provenance=Provenance(connector="ai_chat", source_id="rev-ma-2"),
                privacy=Privacy(tier="shareable"),
            )
        )
        # Multi-event order B: older=specific (`license_copy`), newer=generic
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 3000,
                actor="user",
                content={"title": "B1", "text": f'营业执照副本: "{multi_b}"'},
                provenance=Provenance(connector="ai_chat", source_id="rev-mb-1"),
                privacy=Privacy(tier="shareable"),
            )
        )
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="turn",
                t_start=ts - 2000,
                actor="user",
                content={"title": "B2", "text": f'普通执照: "{multi_b}"'},
                provenance=Provenance(connector="ai_chat", source_id="rev-mb-2"),
                privacy=Privacy(tier="shareable"),
            )
        )
    finally:
        store.close()

    res = discover_document_candidates(
        vault_dir=vault_dir,
        data_dir=data_dir,
        from_history=True,
        include_common_dirs=False,
        shareable_only=True,
        limit=25,
        home=fake_home,
    )
    by_name = {c["filename"]: c for c in res["candidates"]}

    # P1 #1: Both locator-only and event_json-only attachment events MUST be found!
    assert loc_only_pdf.name in by_name
    assert by_name[loc_only_pdf.name]["suggested_slot"] == "passport_bio"
    assert att_only_pdf.name in by_name
    assert by_name[att_only_pdf.name]["suggested_slot"] == "license_original"

    # P2 #4: Plurals matched cleanly
    assert by_name[plural_pass.name]["suggested_slot"] == "passport_bio"
    assert by_name[plural_lic.name]["suggested_slot"] == "license_original"
    assert by_name[plural_id.name]["suggested_slot"] == "id_front"

    # P2 #5: Conflicting parent slot dropped + both multi-event orders refine cleanly
    c_conf = by_name[id_front_in_back_dir.name]
    assert c_conf["suggested_slot"] == "id_front"
    assert "parent:id_back" not in c_conf["matched_signals"]
    assert by_name[multi_a.name]["suggested_slot"] == "license_stamped"
    assert by_name[multi_b.name]["suggested_slot"] == "license_copy"

    # P1 #2: Relative `vault_dir=Path(".")` when cwd is outside `docs` MUST NOT reject candidates!
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir(parents=True)
    monkeypatch.chdir(other_cwd)
    res_rel_vault = discover_document_candidates(
        vault_dir=Path("."),
        data_dir=data_dir,
        from_history=True,
        include_common_dirs=False,
        shareable_only=True,
        limit=25,
        home=fake_home,
    )
    assert res_rel_vault["ok"] is True
    assert loc_only_pdf.name in {c["filename"] for c in res_rel_vault["candidates"]}




