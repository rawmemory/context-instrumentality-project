#!/usr/bin/env bash
# Raw Memory · All-in-One Core Beta Installer (macOS)
# Usage:
#   curl -fsSL https://rawmemory.app/install | bash
#   bash install-beta.sh --local-dir ./release-staging/v0.5.0-beta.1/assets
#
# Compatible with macOS default Bash 3.2+. Never touches or deletes existing user memory data.

set -euo pipefail

RELEASE_TAG="${RAWMEMORY_RELEASE_TAG:-v0.5.0-beta.5}"
BASE_URL="${RAWMEMORY_BASE_URL:-https://github.com/rawmemory/context-instrumentality-project/releases/download/${RELEASE_TAG}}"
FALLBACK_BASE_URL="${RAWMEMORY_FALLBACK_BASE_URL:-https://rawmemory.app/install-assets}"
LOCAL_DIR=""
DATA_DIR="${CONTEXT_HUB_DATA_DIR:-$HOME/.local/share/context-hub-v2}"
APPS_DIR="${RAWMEMORY_APPS_DIR:-/Applications}"
APPS_DIR_CUSTOM=0
BIN_DIR="${RAWMEMORY_BIN_DIR:-$HOME/.local/bin}"
SKIP_CLIP=0
SKIP_SKILL=0
NO_LAUNCH=0
DRY_RUN=0

WHEEL_FILE="context_instrumentality-0.5.0b5-py3-none-any.whl"
MV3_FILE="read-for-agent-mv3-v0.5.0.zip"
DMG_FILE="RawMemory-v0.5.0-beta.5-darwin-arm64.dmg"
CLIP_FILE="Clip-for-Agent-v0.1.5-darwin-arm64.zip"
CLIP_EXPECTED_VERSION="0.1.5"
CLIP_EXPECTED_BUILD="7"
SKILL_FILE="record-for-agent-skill-v0.2.1-beta.1.zip"
DIAG_FILE="diagnostics.sh"
COMMUNITY_REGISTRY_URL="https://rawmemory.app/registry.json"

derive_release_filenames() {
  local tag="$1"
  local clean="${tag#v}"
  local pep440="$clean"
  if [[ "$clean" =~ ^([0-9]+\.[0-9]+\.[0-9]+)-beta\.([0-9]+)$ ]]; then
    pep440="${BASH_REMATCH[1]}b${BASH_REMATCH[2]}"
  elif [[ "$clean" =~ ^([0-9]+\.[0-9]+\.[0-9]+)-alpha\.([0-9]+)$ ]]; then
    pep440="${BASH_REMATCH[1]}a${BASH_REMATCH[2]}"
  elif [[ "$clean" =~ ^([0-9]+\.[0-9]+\.[0-9]+)-rc\.([0-9]+)$ ]]; then
    pep440="${BASH_REMATCH[1]}rc${BASH_REMATCH[2]}"
  fi
  WHEEL_FILE="context_instrumentality-${pep440}-py3-none-any.whl"
  DMG_FILE="RawMemory-${tag}-darwin-arm64.dmg"
}
derive_release_filenames "$RELEASE_TAG"

usage() {
  cat <<'EOF'
Raw Memory Core Beta Installer (v0.5.0-beta.5)

Options:
  --tag <tag>           Release tag to fetch (default: v0.5.0-beta.5)
  --base-url <url>      Custom download base URL
  --local-dir <dir>     Install from local staged assets directory (offline-friendly)
  --data-dir <dir>      Data & isolated runtime dir (default: ~/.local/share/context-hub-v2)
  --apps-dir <dir>      Target Applications dir (default: /Applications)
  --bin-dir <dir>       CLI symlink dir (default: ~/.local/bin)
  --skip-clip           Do not install Clip for Agent.app
  --skip-skill          Do not stage record-for-agent local audio skill
  --no-launch           Do not launch Raw Memory.app after install
  --dry-run             Print planned installation steps without writing
  -h, --help            Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --tag)
      RELEASE_TAG="$2"
      BASE_URL="https://github.com/rawmemory/context-instrumentality-project/releases/download/${RELEASE_TAG}"
      derive_release_filenames "$RELEASE_TAG"
      shift 2
      ;;
    --base-url)
      BASE_URL="${2%/}"
      shift 2
      ;;
    --local-dir)
      LOCAL_DIR="$2"
      shift 2
      ;;
    --data-dir)
      DATA_DIR="$2"
      shift 2
      ;;
    --apps-dir)
      APPS_DIR="$2"
      APPS_DIR_CUSTOM=1
      shift 2
      ;;
    --bin-dir)
      BIN_DIR="$2"
      shift 2
      ;;
    --skip-clip)
      SKIP_CLIP=1
      shift
      ;;
    --skip-skill)
      SKIP_SKILL=1
      shift
      ;;
    --no-launch)
      NO_LAUNCH=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[error] Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

log() {
  printf '\033[1;36m[rawmemory]\033[0m %s\n' "$*" >&2
}

ok() {
  printf '\033[1;32m[ok]\033[0m %s\n' "$*" >&2
}

warn() {
  printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2
}

fail() {
  printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2
  exit 1
}

OS="$(uname -s)"
ARCH="$(uname -m)"
if [ "$OS" != "Darwin" ] && [ "$DRY_RUN" -eq 0 ]; then
  fail "This installer targets macOS (detected: $OS). For Linux/WSL, install the Python wheel via: uv pip install ${WHEEL_FILE}"
fi

# Fallback to ~/Applications if /Applications is not writable and caller didn't override
if [ "$DRY_RUN" -eq 0 ] && [ "$APPS_DIR_CUSTOM" -eq 0 ] && [ ! -w "$APPS_DIR" ]; then
  warn "/Applications is not writable without sudo; installing apps into $HOME/Applications instead."
  APPS_DIR="$HOME/Applications"
fi

if [ "$DRY_RUN" -eq 1 ]; then
  cat <<EOF
Raw Memory Beta Install Plan (${RELEASE_TAG})
  Mode:        $([ -n "$LOCAL_DIR" ] && printf 'local (%s)' "$LOCAL_DIR" || printf 'online (%s)' "$BASE_URL")
  System:      ${OS} ${ARCH}
  Data Dir:    ${DATA_DIR}
  Runtime:     ${DATA_DIR}/runtime (isolated Python 3.12 venv via uv)
  Apps Dir:    ${APPS_DIR}
  CLI Bin Dir: ${BIN_DIR}
  Components:
    - Raw Memory Python Core + Workbench + MCP + Vault (${WHEEL_FILE})
    - Read for Agent MV3 Extension (${MV3_FILE}) -> ${DATA_DIR}/extensions/browser/dist
    - Raw Memory.app (${DMG_FILE}) -> ${APPS_DIR}/Raw Memory.app
    - Clip for Agent.app ($([ "$SKIP_CLIP" -eq 1 ] && echo "SKIP" || echo "${CLIP_FILE}"))
    - Record for Agent Local Skill ($([ "$SKIP_SKILL" -eq 1 ] && echo "SKIP" || echo "${SKILL_FILE}"))
    - Scrubbed Diagnostics Tool (${DIAG_FILE}) -> ${BIN_DIR}/rawmemory-diagnostics
EOF
  exit 0
fi

WORK_DIR="$(mktemp -d /tmp/rawmemory-install.XXXXXX)"
MOUNT_DIR=""

cleanup() {
  if [ -n "$MOUNT_DIR" ] && [ -d "$MOUNT_DIR" ]; then
    hdiutil detach "$MOUNT_DIR" -quiet 2>/dev/null || hdiutil detach "$MOUNT_DIR" -force -quiet 2>/dev/null || true
  fi
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for cand in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
    if [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

ensure_uv() {
  local found=""
  if found="$(find_uv)"; then
    printf '%s\n' "$found"
    return 0
  fi
  log "Installing uv (manages isolated Python 3.12 runtime cleanly without Homebrew)..."
  # Prefer GitHub Releases directly to avoid Cloudflare 403 on shared VPN/proxy IPs; fall back to astral.sh or Homebrew.
  if curl --http1.1 -fsSL --retry 3 --retry-delay 2 --connect-timeout 15 "https://github.com/astral-sh/uv/releases/latest/download/uv-installer.sh" | sh >/dev/null 2>&1; then
    :
  elif curl --http1.1 -fsSL --retry 3 --retry-delay 2 --connect-timeout 15 "https://astral.sh/uv/install.sh" | sh >/dev/null 2>&1; then
    :
  elif command -v brew >/dev/null 2>&1; then
    log "Installer download blocked; installing uv via Homebrew..."
    brew install uv >/dev/null
  fi
  if found="$(find_uv)"; then
    printf '%s\n' "$found"
    return 0
  fi
  fail "Failed to install uv automatically. Please run 'brew install uv' (or see https://docs.astral.sh/uv/) and re-run this installer."
}

verify_sha256_if_available() {
  local file_path="$1"
  local sha_path="$2"
  if [ ! -f "$sha_path" ]; then
    return 0
  fi
  local expected actual
  expected="$(awk '{print $1; exit}' "$sha_path")"
  if [ -z "$expected" ]; then
    return 0
  fi
  actual="$(shasum -a 256 "$file_path" | awk '{print $1}')"
  if [ "$expected" != "$actual" ]; then
    fail "SHA-256 mismatch for $(basename "$file_path")! expected=${expected} actual=${actual}"
  fi
  ok "Verified SHA-256: $(basename "$file_path") (${actual:0:12}...)"
}

fetch_asset() {
  local filename="$1"
  local required="${2:-1}"
  local dst="$WORK_DIR/$filename"
  local sha_dst="$WORK_DIR/${filename}.sha256"

  if [ -n "$LOCAL_DIR" ]; then
    if [ -f "$LOCAL_DIR/$filename" ]; then
      cp "$LOCAL_DIR/$filename" "$dst"
      if [ -f "$LOCAL_DIR/${filename}.sha256" ]; then
        cp "$LOCAL_DIR/${filename}.sha256" "$sha_dst"
        verify_sha256_if_available "$dst" "$sha_dst"
      fi
      printf '%s\n' "$dst"
      return 0
    fi
    if [ "$required" -eq 1 ]; then
      fail "Required local asset missing: $LOCAL_DIR/$filename"
    fi
    return 1
  fi

  log "Downloading ${filename}..."
  if ! curl --http1.1 -fL --retry 3 --retry-delay 2 --retry-all-errors --connect-timeout 15 --speed-time 15 --speed-limit 4096 --max-time 120 -o "$dst" "${BASE_URL}/${filename}"; then
    if [ -n "${FALLBACK_BASE_URL:-}" ] && [ "$FALLBACK_BASE_URL" != "$BASE_URL" ]; then
      warn "Primary download failed for ${filename}; retrying via rawmemory.app edge mirror..."
      if ! curl --http1.1 -fL --retry 3 --retry-delay 2 --retry-all-errors --connect-timeout 15 --speed-time 15 --speed-limit 4096 --max-time 120 -o "$dst" "${FALLBACK_BASE_URL}/${filename}"; then
        if [ "$required" -eq 1 ]; then
          fail "Failed to download required asset: ${filename}"
        fi
        return 1
      fi
    else
      if [ "$required" -eq 1 ]; then
        fail "Failed to download required asset: ${BASE_URL}/${filename}"
      fi
      return 1
    fi
  fi
  if curl --http1.1 -fsL --retry 3 --retry-delay 2 --connect-timeout 10 --max-time 20 -o "$sha_dst" "${BASE_URL}/${filename}.sha256" 2>/dev/null \
    || curl --http1.1 -fsL --retry 3 --retry-delay 2 --connect-timeout 10 --max-time 20 -o "$sha_dst" "${FALLBACK_BASE_URL}/${filename}.sha256" 2>/dev/null; then
    verify_sha256_if_available "$dst" "$sha_dst"
  fi
  printf '%s\n' "$dst"
}

echo ""
echo "============================================================"
echo "  Raw Memory · Core Beta Installer (${RELEASE_TAG})"
echo "  Local-first Personal Raw Data & Memory Engine"
echo "============================================================"
echo ""

# 1. Ensure uv
UV_BIN="$(ensure_uv)"
ok "Using uv: $UV_BIN ($("$UV_BIN" --version))"

# 2. Provision TCC-safe isolated Python 3.12 runtime
mkdir -p "$DATA_DIR" "$BIN_DIR" "$APPS_DIR"
chmod 700 "$DATA_DIR" 2>/dev/null || true

RUNTIME_DIR="$DATA_DIR/runtime"
RUNTIME_PY="$RUNTIME_DIR/bin/python"

if [ ! -x "$RUNTIME_PY" ]; then
  log "Creating isolated Python 3.12 runtime at ${RUNTIME_DIR}..."
  "$UV_BIN" venv --python 3.12 "$RUNTIME_DIR"
fi

WHEEL_PATH="$(fetch_asset "$WHEEL_FILE" 1)"
log "Installing Raw Memory engine wheel into isolated runtime..."
PIP_INDEX_ARGS=""
if [ -z "${UV_DEFAULT_INDEX:-}" ] && [ -z "${UV_INDEX_URL:-}" ]; then
  # Fast mirror detection for users on direct China networks (auto-falls back to official PyPI on any error)
  PYPI_MS="$(LC_ALL=C curl -fsSI -o /dev/null -w '%{time_total}' --max-time 3 https://pypi.org/simple/pip/ 2>/dev/null)" || PYPI_MS="9.0"
  ALIYUN_MS="$(LC_ALL=C curl -fsSI -o /dev/null -w '%{time_total}' --max-time 2 https://mirrors.aliyun.com/pypi/simple/pip/ 2>/dev/null)" || ALIYUN_MS="9.0"
  [ -n "$PYPI_MS" ] || PYPI_MS="9.0"
  [ -n "$ALIYUN_MS" ] || ALIYUN_MS="9.0"
  if LC_ALL=C awk -v a="$ALIYUN_MS" -v p="$PYPI_MS" 'BEGIN{exit !(((a + 0) * 1.5) < (p + 0) && (p + 0) > 0.35 && (a + 0) < 2.0)}' 2>/dev/null; then
    log "Detected faster regional PyPI mirror (Aliyun); accelerating dependency install..."
    PIP_INDEX_ARGS="--default-index https://mirrors.aliyun.com/pypi/simple"
  else
    TUNA_MS="$(LC_ALL=C curl -fsSI -o /dev/null -w '%{time_total}' --max-time 2 https://pypi.tuna.tsinghua.edu.cn/simple/pip/ 2>/dev/null)" || TUNA_MS="9.0"
    [ -n "$TUNA_MS" ] || TUNA_MS="9.0"
    if LC_ALL=C awk -v t="$TUNA_MS" -v p="$PYPI_MS" 'BEGIN{exit !((t + 0) < (p + 0) && (p + 0) > 0.5 && (t + 0) < 2.5)}' 2>/dev/null; then
      log "Detected faster regional PyPI mirror (Tsinghua); accelerating dependency install..."
      PIP_INDEX_ARGS="--default-index https://pypi.tuna.tsinghua.edu.cn/simple"
    fi
  fi
fi
if [ -n "$PIP_INDEX_ARGS" ]; then
  # shellcheck disable=SC2086
  "$UV_BIN" pip install $PIP_INDEX_ARGS --python "$RUNTIME_PY" --reinstall-package context-instrumentality "$WHEEL_PATH" \
    || "$UV_BIN" pip install --python "$RUNTIME_PY" --reinstall-package context-instrumentality "$WHEEL_PATH"
else
  "$UV_BIN" pip install --python "$RUNTIME_PY" --reinstall-package context-instrumentality "$WHEEL_PATH"
fi
ok "Installed context-instrumentality into ${RUNTIME_DIR}"

# Symlink CLIs into $BIN_DIR
for cli in raw-memory raw-memory-eval raw-collectors raw-vault; do
  if [ -x "$RUNTIME_DIR/bin/$cli" ]; then
    ln -sf "$RUNTIME_DIR/bin/$cli" "$BIN_DIR/$cli"
  fi
done
ok "Linked CLIs into ${BIN_DIR} (raw-memory, raw-memory-eval, raw-collectors, raw-vault)"

# 3. Stage Read for Agent MV3 Browser Extension
MV3_ZIP="$(fetch_asset "$MV3_FILE" 1)"
EXT_DST="$DATA_DIR/extensions/browser/dist"
rm -rf "$EXT_DST"
mkdir -p "$EXT_DST"
unzip -q -o "$MV3_ZIP" -d "$EXT_DST"
ok "Staged Read for Agent MV3 extension at ${EXT_DST}"

# 4. Install Raw Memory.app (Apple Silicon)
if [ "$ARCH" = "arm64" ]; then
  DMG_PATH="$(fetch_asset "$DMG_FILE" 1)"
  MOUNT_DIR="$WORK_DIR/mnt-rawmemory"
  mkdir -p "$MOUNT_DIR"
  log "Mounting ${DMG_FILE}..."
  hdiutil attach "$DMG_PATH" -nobrowse -readonly -mountpoint "$MOUNT_DIR" >/dev/null
  if [ ! -d "$MOUNT_DIR/Raw Memory.app" ]; then
    fail "Raw Memory.app not found inside DMG"
  fi

  # Gracefully quit existing app only when updating live system/user Applications
  if [ "$APPS_DIR_CUSTOM" -eq 0 ]; then
    osascript -e 'quit app "Raw Memory"' 2>/dev/null || true
    sleep 1
    killall RawMemoryApp 2>/dev/null || true
  fi

  rm -rf "$APPS_DIR/Raw Memory.app"
  ditto --noextattr --norsrc "$MOUNT_DIR/Raw Memory.app" "$APPS_DIR/Raw Memory.app"
  hdiutil detach "$MOUNT_DIR" -quiet 2>/dev/null || true
  MOUNT_DIR=""

  xattr -cr "$APPS_DIR/Raw Memory.app" 2>/dev/null || true
  codesign --verify --deep --strict "$APPS_DIR/Raw Memory.app"
  ok "Installed & verified: $APPS_DIR/Raw Memory.app"
else
  warn "Skipping Raw Memory.app DMG install (beta desktop binary is arm64; detected $ARCH). CLI & Workbench remain fully available via: ${BIN_DIR}/raw-memory-eval workbench"
fi

# 5. Install Clip for Agent.app (optional companion, enabled by default)
if [ "$SKIP_CLIP" -eq 0 ] && [ "$ARCH" = "arm64" ]; then
  CLIP_APP_DST="$APPS_DIR/Clip for Agent.app"
  CLIP_UP_TO_DATE=0
  if [ -d "$CLIP_APP_DST" ] && [ -f "$CLIP_APP_DST/Contents/Info.plist" ]; then
    CUR_CLIP_VER="$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$CLIP_APP_DST/Contents/Info.plist" 2>/dev/null || true)"
    CUR_CLIP_BLD="$(/usr/libexec/PlistBuddy -c "Print :CFBundleVersion" "$CLIP_APP_DST/Contents/Info.plist" 2>/dev/null || true)"
    if [ "$CUR_CLIP_VER" = "$CLIP_EXPECTED_VERSION" ] && [ "$CUR_CLIP_BLD" = "$CLIP_EXPECTED_BUILD" ] && codesign --verify --deep --strict "$CLIP_APP_DST" 2>/dev/null; then
      CLIP_UP_TO_DATE=1
      ok "Clip for Agent.app already up to date (v${CUR_CLIP_VER} build ${CUR_CLIP_BLD}); skipping re-download"
    fi
  fi
  if [ "$CLIP_UP_TO_DATE" -eq 0 ]; then
    if CLIP_ZIP="$(fetch_asset "$CLIP_FILE" 0)"; then
      CLIP_STAGE="$WORK_DIR/clip-stage"
      mkdir -p "$CLIP_STAGE"
      if unzip -q -o "$CLIP_ZIP" -d "$CLIP_STAGE" && [ -d "$CLIP_STAGE/Clip for Agent.app" ]; then
        if [ "$APPS_DIR_CUSTOM" -eq 0 ]; then
          osascript -e 'quit app "Clip for Agent"' 2>/dev/null || true
          sleep 0.8
          killall ClipContext 2>/dev/null || true
          killall "Clip for Agent" 2>/dev/null || true
        fi
        if rm -rf "$CLIP_APP_DST" 2>/dev/null \
          && ditto --noextattr --norsrc "$CLIP_STAGE/Clip for Agent.app" "$CLIP_APP_DST" \
          && { xattr -cr "$CLIP_APP_DST" 2>/dev/null || true; } \
          && codesign --verify --deep --strict "$CLIP_APP_DST"; then
          ok "Installed & verified: $CLIP_APP_DST"
        else
          warn "Could not replace optional $CLIP_APP_DST (check permissions or quit Clip for Agent); continuing Raw Memory install."
        fi
      else
        warn "Clip for Agent.app not found inside ${CLIP_FILE}; skipping."
      fi
    else
      warn "Optional asset ${CLIP_FILE} unavailable; skipping Clip for Agent."
    fi
  fi
fi

# 6. Stage Record for Agent local audio skill
if [ "$SKIP_SKILL" -eq 0 ]; then
  if SKILL_ZIP="$(fetch_asset "$SKILL_FILE" 0)"; then
    SKILL_BASE="$DATA_DIR/skills"
    mkdir -p "$SKILL_BASE"
    rm -rf "$SKILL_BASE/record-for-agent"
    unzip -q -o "$SKILL_ZIP" -d "$SKILL_BASE"
    ok "Staged Record for Agent skill at ${SKILL_BASE}/record-for-agent"
  else
    warn "Optional asset ${SKILL_FILE} unavailable; skipping Record for Agent skill."
  fi
fi

# 7. Install scrubbed diagnostics helper
if DIAG_PATH="$(fetch_asset "$DIAG_FILE" 0)"; then
  cp "$DIAG_PATH" "$BIN_DIR/rawmemory-diagnostics"
  chmod 755 "$BIN_DIR/rawmemory-diagnostics"
  ok "Installed diagnostics exporter: ${BIN_DIR}/rawmemory-diagnostics"
elif [ -n "$LOCAL_DIR" ] && [ -f "$(dirname "$LOCAL_DIR")/diagnostics.sh" ]; then
  cp "$(dirname "$LOCAL_DIR")/diagnostics.sh" "$BIN_DIR/rawmemory-diagnostics"
  chmod 755 "$BIN_DIR/rawmemory-diagnostics"
  ok "Installed diagnostics exporter: ${BIN_DIR}/rawmemory-diagnostics"
fi

# 8. CLI smoke verification
"$RUNTIME_DIR/bin/raw-memory" --help >/dev/null
"$RUNTIME_DIR/bin/raw-vault" --help >/dev/null
"$RUNTIME_DIR/bin/raw-collectors" --help >/dev/null
ok "Verified isolated CLI binaries (raw-memory / raw-collectors / raw-vault)"

# 8b. Install nightly AutoDream LaunchAgent on live default macOS installs (non-fatal)
if [ "$APPS_DIR_CUSTOM" -eq 0 ] && [ "$DATA_DIR" = "$HOME/.local/share/context-hub-v2" ]; then
  if "$RUNTIME_PY" -c "from pathlib import Path; from context_collectors.service import sync_dream_launchagent; sync_dream_launchagent(data_dir=Path('$DATA_DIR'), load=True)" >/dev/null 2>&1; then
    ok "Configured nightly AutoDream schedule (app.rawmemory.dream.plist)"
  fi
fi

# 9. Launch Raw Memory.app (auto-opens native Workbench window), wait up to 20s for cold-start Workbench
WORKBENCH_LIVE=0
APP_LAUNCHED=0
if [ "$NO_LAUNCH" -eq 0 ] && [ "$ARCH" = "arm64" ] && [ -d "$APPS_DIR/Raw Memory.app" ]; then
  log "Launching Raw Memory.app (first-time cold start may take 5-15s)..."
  if open -a "$APPS_DIR/Raw Memory.app" --args --open-workbench 2>/dev/null; then
    APP_LAUNCHED=1
  fi
  sleep 1
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31 32 33 34 35 36 37 38 39 40; do
    if curl -fsS --max-time 1 "http://127.0.0.1:8765/api/v2/health" >/dev/null 2>&1; then
      WORKBENCH_LIVE=1
      break
    fi
    sleep 0.5
  done
  if [ "$WORKBENCH_LIVE" -eq 1 ]; then
    ok "Raw Memory Workbench is LIVE at http://127.0.0.1:8765/"
    if [ "$APP_LAUNCHED" -eq 0 ]; then
      open "http://127.0.0.1:8765/#agents" 2>/dev/null || true
    fi
  else
    warn "Raw Memory.app is still starting (:8765). If no window appeared, click the Raw Memory icon in the top-right menu bar -> Open Workbench."
  fi
fi

echo ""
echo "============================================================"
echo "  ✅ Raw Memory 安装完成！ (${RELEASE_TAG})"
echo "============================================================"
echo ""
echo "  👉 只需要做 1 步即可开始使用："
if [ "$WORKBENCH_LIVE" -eq 1 ] && [ "$APP_LAUNCHED" -eq 1 ]; then
echo "     在刚刚弹出的 Raw Memory 窗口里（或浏览器访问 http://127.0.0.1:8765/），"
else
echo "     浏览器打开 http://127.0.0.1:8765/#agents （或点右上角菜单栏 Raw Memory 图标），"
fi
echo "     找到你常用的 AI（Claude Code / Cursor / Codex 等），点一下「一键接入」即可！"
echo ""
echo "  💡 以后随时可从 Mac 右上角菜单栏的 Raw Memory 图标打开工作台。"
echo ""
echo "  ── 以下均为可选增强，用顺手后再按需开启（现在完全不用管）──"
echo "  · 浏览器阅读插件目录：${EXT_DST}"
if [ "$SKIP_CLIP" -eq 0 ] && [ -d "$APPS_DIR/Clip for Agent.app" ]; then
echo "  · 剪贴板伴侣：已安装 Clip for Agent（快捷键 ⌘⇧C）"
fi
echo "  · 更多连接器 / 完整文档 / 问题反馈：https://rawmemory.app/beta"
echo "  · 隐私脱敏诊断导出：${BIN_DIR}/rawmemory-diagnostics"
echo "============================================================"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    ZSHRC_HAS_BIN=0
    if [ -f "$HOME/.zshrc" ] && grep -qsF "$BIN_DIR" "$HOME/.zshrc"; then
      ZSHRC_HAS_BIN=1
    elif [ -f "$HOME/.zshrc" ] && [ "$BIN_DIR" = "$HOME/.local/bin" ] && grep -qsE '(\$HOME|~)/\.local/bin' "$HOME/.zshrc"; then
      ZSHRC_HAS_BIN=1
    fi
    if [ "$ZSHRC_HAS_BIN" -eq 0 ]; then
      echo ""
      echo "提示：如需在终端直接运行 raw-memory 命令，可将以下一行加入 ~/.zshrc："
      echo "  export PATH=\"${BIN_DIR}:\$PATH\""
    fi
    ;;
esac
