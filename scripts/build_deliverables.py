#!/usr/bin/env python3
"""Build reproducible, 100% platform-neutral core deliverable artifacts for Raw Memory.

Outputs strictly into gitignored `dist/deliverables/` with a SHA-256 `MANIFEST.json`:
  1. `python/`: `context_instrumentality-*.whl` + `.tar.gz`
  2. `browser-mv3/`: `read-for-agent-mv3-v*.zip` + `.sha256` (after running `vitest` + `tsc` + `esbuild`)
  3. `macos-app/`: clean, platform-neutral `Raw Memory.app` + `RawMemory-v*.dmg` (on macOS)

Third-party IM / social connectors are distributed separately as community `.rmplugin` packages.
"""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_ROOT = REPO_ROOT / "dist" / "deliverables"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(cmd: list[str], *, cwd: Path | None = None) -> None:
    print(f"[deliverables] $ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(cwd or REPO_ROOT), check=True)


def build_python_packages() -> list[dict[str, Any]]:
    py_dir = OUT_ROOT / "python"
    if py_dir.exists():
        shutil.rmtree(py_dir)
    py_dir.mkdir(parents=True, exist_ok=True)
    _run(["uv", "build", "--out-dir", str(py_dir)])

    wheels = sorted(py_dir.glob("*.whl"))
    if not wheels:
        raise RuntimeError("No Python wheel produced by `uv build`")

    artifacts: list[dict[str, Any]] = []
    for f in sorted(py_dir.iterdir()):
        if f.is_file() and (f.suffix == ".whl" or f.name.endswith(".tar.gz")):
            artifacts.append(
                {
                    "kind": "python_wheel" if f.suffix == ".whl" else "python_sdist",
                    "path": str(f.relative_to(OUT_ROOT)),
                    "bytes": f.stat().st_size,
                    "sha256": _sha256(f),
                }
            )
    return artifacts


def build_browser_mv3() -> list[dict[str, Any]]:
    ext_root = REPO_ROOT / "extensions" / "browser"
    _run(["npm", "--prefix", str(ext_root), "test"])
    _run(["npm", "--prefix", str(ext_root), "run", "package"])

    mv3_dir = OUT_ROOT / "browser-mv3"
    if mv3_dir.exists():
        shutil.rmtree(mv3_dir)
    mv3_dir.mkdir(parents=True, exist_ok=True)

    rel_dir = ext_root / "dist-release"
    artifacts: list[dict[str, Any]] = []
    for f in sorted(rel_dir.glob("read-for-agent-mv3-v*.zip")):
        dst = mv3_dir / f.name
        shutil.copy2(f, dst)
        digest = _sha256(dst)
        (mv3_dir / f"{f.name}.sha256").write_text(f"{digest}  {f.name}\n", encoding="utf-8")
        artifacts.append(
            {
                "kind": "browser_mv3_zip",
                "path": str(dst.relative_to(OUT_ROOT)),
                "unpacked_dir": str((ext_root / "dist").relative_to(REPO_ROOT)),
                "bytes": dst.stat().st_size,
                "sha256": digest,
            }
        )
    return artifacts


def build_macos_desktop_app() -> list[dict[str, Any]]:
    if platform.system() != "Darwin":
        return []
    script = REPO_ROOT / "native" / "RawMemoryApp" / "scripts" / "build_app.sh"
    if not script.is_file():
        return []
    app_out = OUT_ROOT / "macos-app"
    _run(["bash", str(script), "--dmg", f"--out-dir={app_out}"])
    artifacts: list[dict[str, Any]] = []
    for dmg in sorted(app_out.glob("RawMemory-v*.dmg")):
        artifacts.append(
            {
                "kind": "macos_desktop_dmg",
                "path": str(dmg.relative_to(OUT_ROOT)),
                "app_bundle": str((app_out / "Raw Memory.app").relative_to(OUT_ROOT)),
                "arch": platform.machine(),
                "bytes": dmg.stat().st_size,
                "sha256": _sha256(dmg),
            }
        )
    return artifacts


def main() -> int:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    # Remove any legacy platform-specific artifact folders
    legacy_ocr = OUT_ROOT / "macos-wechat-ocr"
    if legacy_ocr.exists():
        shutil.rmtree(legacy_ocr)

    py_artifacts = build_python_packages()
    mv3_artifacts = build_browser_mv3()
    macos_artifacts = build_macos_desktop_app()
    dmg_rel = (
        macos_artifacts[0]["path"]
        if macos_artifacts
        else "macos-app/RawMemory-v0.5.0-beta.6-darwin-arm64.dmg"
    )

    manifest: dict[str, Any] = {
        "release_version": "0.5.0-beta.6",
        "platform": platform.system(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "artifacts": [
            *py_artifacts,
            *mv3_artifacts,
            *macos_artifacts,
        ],
        "quickstart": {
            "one_line_install": "curl -fsSL https://rawmemory.app/install-beta.sh | bash",
            "install_macos_app": f"Open dist/deliverables/{dmg_rel} and drag Raw Memory.app to /Applications",
            "install_services": "uv run raw-collectors service install",
            "check_readiness": "uv run raw-collectors readiness",
            "load_mv3_extension": "Open chrome://extensions -> Developer mode -> Load unpacked -> ~/.local/share/context-hub-v2/extensions/browser/dist",
            "install_plugins": "Open Raw Memory -> Connectors -> Install .rmplugin or community registry URL",
        },
    }
    manifest_path = OUT_ROOT / "MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[deliverables] Wrote {manifest_path}")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
