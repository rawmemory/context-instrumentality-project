"""Extensible Channel Registry for Raw Memory & the `X for Agent` product family.

Explicitly reserves canonical source namespaces, default privacy tiers, and collector slots
so new personal context channels can be plugged in without schema migrations or privacy drift.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    channel_id: str
    product_name: str
    source: str
    category: str  # "active" | "ready" | "builtin_official" | "reserved"
    default_privacy: str  # "shareable" | "redacted" | "local_only"
    collector_name: str | None
    description: str
    tier: str = "builtin"  # "builtin" | "reserved"
    toggleable: bool = False
    default_enabled: bool = True
    unified_into: str | None = None
    consumption_mode: str = "narrative"  # "narrative" | "live_state" | "hybrid"
    icon: str = ""


BUILTIN_OFFICIAL_MODULE_SOURCES: frozenset[str] = frozenset(
    {"calendar.local", "notes.obsidian", "dev.github"}
)
BUILTIN_CORE_SOURCES: frozenset[str] = frozenset(
    {"browser", "ai_chat", "clipboard", "window", "voice", "vault"}
)


CHANNEL_REGISTRY: tuple[ChannelSpec, ...] = (
    ChannelSpec(
        channel_id="ai_chat",
        product_name="AI Session Collector",
        source="ai_chat",
        category="active",
        default_privacy="shareable",
        collector_name="ai_chat",
        description="11-provider local AI coding/chat transcripts (Antigravity, Codex, Claude, Cursor, OpenCode, etc.) with No-Echo stripping",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        consumption_mode="narrative",
        icon="ai_chat",
    ),
    ChannelSpec(
        channel_id="clipboard",
        product_name="Clip for Agent",
        source="clipboard",
        category="active",
        default_privacy="shareable",
        collector_name="clipcontext",
        description="macOS clipboard collector with lossless PNG compaction, Chromium source-URL anchors, and revocation sync",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        consumption_mode="narrative",
        icon="clipboard",
    ),
    ChannelSpec(
        channel_id="voice",
        product_name="Record for Agent",
        source="voice",
        category="active",
        default_privacy="shareable",
        collector_name="audio",
        description="Apple Watch / iPhone audio library with local SenseVoice-Small + Silero-VAD offline transcription",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        consumption_mode="narrative",
        icon="voice",
    ),
    ChannelSpec(
        channel_id="browser",
        product_name="Read for Agent",
        source="browser",
        category="active",
        default_privacy="shareable",
        collector_name="browser",
        description="Lock-free multi-browser history, search queries & bookmarks (Chrome/Arc/Ego Lite/Brave/Edge/Safari/Firefox) + MV3 Defuddle Markdown, append-only highlights & Promnesia sidebar",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        consumption_mode="narrative",
        icon="browser",
    ),
    ChannelSpec(
        channel_id="vault",
        product_name="Vault for Agent",
        source="vault",
        category="active",
        default_privacy="redacted",
        collector_name=None,
        description="Isolated AES-256-GCM encrypted store for Self/Partner/Company profiles, ID docs, Business Licenses, autofill fields & API keys (syncs masked pointers only)",
        tier="builtin",
        toggleable=False,
        default_enabled=True,
        consumption_mode="live_state",
        icon="vault",
    ),
    ChannelSpec(
        channel_id="window",
        product_name="Focus for Agent",
        source="window",
        category="ready",
        default_privacy="shareable",
        collector_name="window",
        description="Native macOS frontmost-window focus & ActivityWatch bridge with dwell coalescing & password/incognito blocking",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        consumption_mode="narrative",
        icon="window",
    ),
    ChannelSpec(
        channel_id="calendar",
        product_name="Apple 日历与提醒事项",
        source="calendar.local",
        category="builtin_official",
        default_privacy="shareable",
        collector_name="calendar",
        description="官方内置系统日历与提醒事项只读同步，采用系统原生权限按需增量读取日程与待办",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        unified_into=None,
        consumption_mode="live_state",
        icon="calendar",
    ),
    ChannelSpec(
        channel_id="notes_obsidian",
        product_name="Obsidian / 本地 Markdown 知识库",
        source="notes.obsidian",
        category="builtin_official",
        default_privacy="shareable",
        collector_name="obsidian",
        description="官方内置本地 Markdown 与 Obsidian 知识库只读索引与挂载，统一收敛至「知识」标签页",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        unified_into="knowledge",
        consumption_mode="narrative",
        icon="doc",
    ),
    ChannelSpec(
        channel_id="github",
        product_name="GitHub 开发活动",
        source="dev.github",
        category="builtin_official",
        default_privacy="shareable",
        collector_name="github",
        description="官方内置开放标准 API 与 gh CLI 集成，只读同步 PR、Issue 与代码提交活动",
        tier="builtin",
        toggleable=True,
        default_enabled=True,
        unified_into=None,
        consumption_mode="hybrid",
        icon="code",
    ),
    ChannelSpec(
        channel_id="email",
        product_name="Mail for Agent (Reserved)",
        source="email.local",
        category="reserved",
        default_privacy="local_only",
        collector_name=None,
        description="Reserved channel for local Mail / IMAP / JMAP threads (strict local_only default)",
        tier="reserved",
        toggleable=False,
        default_enabled=False,
        consumption_mode="narrative",
        icon="mail",
    ),
    ChannelSpec(
        channel_id="location",
        product_name="Location for Agent (Reserved)",
        source="location",
        category="reserved",
        default_privacy="local_only",
        collector_name=None,
        description="Reserved channel for Overland / local dwell-place clustering (strict local_only default)",
        tier="reserved",
        toggleable=False,
        default_enabled=False,
        consumption_mode="narrative",
        icon="globe",
    ),
)


def list_channel_specs() -> list[dict[str, Any]]:
    return [asdict(spec) for spec in CHANNEL_REGISTRY]


def get_channel_spec_by_source(source: str) -> ChannelSpec | None:
    target = str(source or "").strip()
    for spec in CHANNEL_REGISTRY:
        if spec.source == target:
            return spec
    return None


def get_builtin_module_specs() -> list[dict[str, Any]]:
    """Return all official built-in channel & promoted official module specs (`tier == 'builtin'`)."""
    return [asdict(spec) for spec in CHANNEL_REGISTRY if spec.tier == "builtin"]
