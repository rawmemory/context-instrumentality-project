import AppKit
import SwiftUI

// MARK: - Adaptive Quiet-macOS Palette (crisp surface over any desktop/window background)

private struct MenuBarPalette {
    let isDark: Bool

    var canvas: Color {
        isDark
            ? Color(red: 0.094, green: 0.094, blue: 0.110)   // #18181C
            : Color(red: 0.969, green: 0.969, blue: 0.976)   // #F7F7F9
    }

    var surface: Color {
        isDark
            ? Color(red: 0.133, green: 0.133, blue: 0.157)   // #222228
            : Color.white
    }

    var surfaceSubtle: Color {
        isDark ? Color.white.opacity(0.055) : Color.black.opacity(0.042)
    }

    var hover: Color {
        isDark ? Color.white.opacity(0.085) : Color.black.opacity(0.055)
    }

    var hairline: Color {
        isDark ? Color.white.opacity(0.085) : Color.black.opacity(0.075)
    }

    var ink: Color {
        isDark
            ? Color(red: 0.945, green: 0.945, blue: 0.965)   // #F1F1F6
            : Color(red: 0.094, green: 0.094, blue: 0.106)   // #18181B
    }

    var inkSecondary: Color {
        isDark
            ? Color(red: 0.635, green: 0.635, blue: 0.682)   // #A2A2AE
            : Color(red: 0.420, green: 0.420, blue: 0.463)   // #6B6B76
    }

    var inkMuted: Color {
        isDark
            ? Color(red: 0.470, green: 0.470, blue: 0.520)
            : Color(red: 0.570, green: 0.570, blue: 0.615)
    }

    var ctaFill: Color {
        isDark
            ? Color(red: 0.945, green: 0.945, blue: 0.965)
            : Color(red: 0.094, green: 0.094, blue: 0.106)
    }

    var ctaInk: Color {
        isDark
            ? Color(red: 0.080, green: 0.080, blue: 0.095)
            : Color.white
    }

    var accent: Color {
        isDark
            ? Color(red: 0.506, green: 0.549, blue: 0.973)   // #818CF8
            : Color(red: 0.310, green: 0.275, blue: 0.898)   // #4F46E5
    }

    var emerald: Color {
        isDark
            ? Color(red: 0.204, green: 0.827, blue: 0.541)   // #34D38A
            : Color(red: 0.086, green: 0.639, blue: 0.388)   // #16A363
    }

    var amber: Color {
        isDark
            ? Color(red: 0.961, green: 0.690, blue: 0.255)   // #F5B041
            : Color(red: 0.851, green: 0.467, blue: 0.024)   // #D97706
    }

    var danger: Color {
        isDark
            ? Color(red: 0.973, green: 0.443, blue: 0.443)
            : Color(red: 0.863, green: 0.149, blue: 0.149)
    }
}

// MARK: - Direction A: Ambient Health Guardian Menu Bar Popover

struct MenuBarView: View {
    @ObservedObject var state: AppState
    @ObservedObject var vaultApprovals: VaultApprovalCoordinator
    @Environment(\.openWindow) private var openWindow
    @Environment(\.colorScheme) private var colorScheme
    @State private var showResourceDetails: Bool = false
    @State private var isUpdatingVaultDelegate: Bool = false

    init(state: AppState) {
        self.state = state
        self.vaultApprovals = state.vaultApprovals
    }

    private var palette: MenuBarPalette {
        MenuBarPalette(isDark: colorScheme == .dark)
    }

    private var stoppedDaemonsCount: Int {
        state.pulse.pluginDaemons.filter { !$0.running }.count
    }

    private var missingPermissionCount: Int {
        [state.permissions.accessibility, state.permissions.fullDiskAccess, state.permissions.calendar]
            .filter { !$0 }
            .count
    }

    private var resourceColor: Color {
        switch state.pulse.resources.level {
        case "high": return palette.danger
        case "elevated": return palette.amber
        default: return palette.emerald
        }
    }

    private var vaultWatcherBadgeMeta: (label: String, detail: String, color: Color) {
        switch vaultApprovals.watcherStatus {
        case "active":
            return ("监听在线", "原生 Vault 审批监听在线，可实时弹出 Agent 授权确认窗", palette.emerald)
        case "reconnecting":
            return ("重连中", "原生 Vault 审批监听正在自动重连本地引擎…", palette.amber)
        case "sleeping":
            return ("休眠暂停", "系统休眠期间已暂停审批监听，唤醒后自动恢复", palette.inkMuted)
        default:
            return ("未运行", "原生 Vault 审批监听未运行，点击可立即恢复", palette.danger)
        }
    }

    private var overallStatusColor: Color {
        if !state.engineOnline { return palette.danger }
        if state.isPrivacyPaused { return palette.amber }
        if state.pulse.resources.level == "high" { return palette.danger }
        if (state.pulse.loaded && !state.pulse.agents.binaryReady)
            || state.pulse.resources.level == "elevated"
            || stoppedDaemonsCount > 0
            || (state.isAppOwnedEngine && !state.collectorProcessRunning)
            || (state.pulse.vault.initialized && !state.isVaultApprovalWatcherActive)
        {
            return palette.amber
        }
        return palette.emerald
    }

    private var agentSummaryBadge: (text: String, color: Color) {
        let ag = state.pulse.agents
        if !state.engineOnline { return ("离线", palette.danger) }
        if state.pulse.loaded && !ag.binaryReady { return ("二进制异常", palette.danger) }
        if ag.connectedCount > 0 { return ("本机已连 \(ag.connectedCount) 个", palette.emerald) }
        if ag.liveSessionCount > 0 { return ("本机已连 \(ag.liveSessionCount) 个", palette.emerald) }
        if ag.remoteEnabled { return ("云端在线", palette.accent) }
        return ("未接入", palette.inkMuted)
    }

    private var headerSubtitle: String {
        if !state.engineOnline {
            return state.isRestartingEngine ? "正在恢复本地引擎…" : "本地引擎离线"
        }
        if state.isPrivacyPaused {
            let mins = max(1, Int(ceil((state.pausedUntil?.timeIntervalSinceNow ?? 0) / 60.0)))
            return "采集已暂停 · 剩余 \(mins) 分钟"
        }
        if state.isSyncing {
            return "正在同步基础来源…"
        }
        if state.pulse.loaded {
            return state.pulse.todayTotal > 0
                ? "运行健康 · 今日 +\(state.pulse.todayTotal.formatted()) 条"
                : "运行健康 · 后台静默守护中"
        }
        return "运行健康 · 正在读取脉搏…"
    }

    private var channelSummaryBadge: (text: String, color: Color) {
        if !state.engineOnline { return ("离线", palette.danger) }
        if state.isPrivacyPaused { return ("已暂停", palette.amber) }
        if stoppedDaemonsCount > 0 { return ("\(stoppedDaemonsCount) 守护已停", palette.amber) }
        if state.isAppOwnedEngine && !state.collectorProcessRunning { return ("采集器恢复中", palette.amber) }
        return ("全部正常", palette.emerald)
    }

    private func openWorkbench(route: String? = nil) {
        openWindow(id: "workbench")
        NSApp.activate(ignoringOtherApps: true)
        if let route, !route.isEmpty {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.14) {
                NotificationCenter.default.post(name: .rawMemoryNavigateRoute, object: route)
            }
        }
    }

    private func channelHealthMeta(for ch: PulseChannelItem) -> (tag: String, dot: Color) {
        if !state.engineOnline { return ("离线", palette.danger) }
        if state.isPrivacyPaused { return ("已暂停", palette.amber) }
        switch ch.source {
        case "window":
            return ("原生守护", palette.emerald)
        case "clipboard":
            let alive = !state.isAppOwnedEngine || state.collectorProcessRunning
            return (alive ? "实时监听" : "恢复中", alive ? palette.emerald : palette.amber)
        case "browser":
            let alive = !state.isAppOwnedEngine || state.collectorProcessRunning
            let tag = state.pulse.mv3Connected ? "MV3 已连" : (alive ? "历史同步" : "恢复中")
            return (tag, alive ? palette.emerald : palette.amber)
        case "ai_chat":
            return ("自动归档", ch.lastTStart > 0 ? palette.emerald : palette.inkMuted)
        default:
            return ("在线", palette.emerald)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            // 1. Hero Health Header
            HStack(spacing: 10) {
                ZStack(alignment: .bottomTrailing) {
                    AppBrandBadge(palette: palette)
                    Circle()
                        .fill(overallStatusColor)
                        .frame(width: 8, height: 8)
                        .overlay(Circle().stroke(palette.canvas, lineWidth: 1.8))
                        .offset(x: 2, y: 2)
                }

                VStack(alignment: .leading, spacing: 1.5) {
                    Text("Raw Memory")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(palette.ink)
                    Text(headerSubtitle)
                        .font(.system(size: 11))
                        .monospacedDigit()
                        .foregroundStyle(
                            !state.engineOnline
                                ? palette.danger
                                : (state.isPrivacyPaused ? palette.amber : palette.inkSecondary)
                        )
                        .lineLimit(1)
                }

                Spacer(minLength: 4)

                IconCircleButton(
                    icon: "arrow.triangle.2.circlepath",
                    spinning: state.isSyncing,
                    disabled: state.isSyncing || !state.engineOnline || state.isPrivacyPaused,
                    tooltip: "立即同步基础来源",
                    palette: palette
                ) {
                    state.syncAllChannelsNow()
                }

                PrimaryPillButton(
                    title: state.engineOnline ? "工作台" : "重启",
                    palette: palette
                ) {
                    if state.engineOnline {
                        openWorkbench()
                    } else {
                        state.restartEngineNow()
                    }
                }
            }
            .padding(.bottom, 1)

            // 1.25 Release Update Banner (appears quietly only when a newer release exists and is not dismissed)
            if state.pulse.update.updateAvailable
                && !state.pulse.update.dismissed
                && !state.pulse.update.latestVersion.isEmpty
            {
                ReleaseUpdateBanner(
                    update: state.pulse.update,
                    palette: palette,
                    onUpdateNow: {
                        state.launchInstallerUpdateInTerminal()
                    },
                    onOpenNotes: {
                        state.openUpdateReleaseNotes()
                    },
                    onDismiss: {
                        state.dismissAvailableUpdate()
                    }
                )
            }

            // 1.5 Pending Local Vault Approval Alert (appears only when an Agent requests T2/T3 Vault access)
            let pendingVaultCount = max(vaultApprovals.pendingRequests.count, state.pulse.vault.pendingRequests)
            if pendingVaultCount > 0 {
                NoticeBannerRow(
                    dotColor: palette.danger,
                    message: "\(pendingVaultCount) 条 Agent 加密资料访问请求待你审批",
                    actionLabel: "审批",
                    palette: palette
                ) {
                    state.ensureVaultApprovalWatcherRunning(forceWake: true)
                    vaultApprovals.showApprovalPanel()
                }
            }

            // 2. Privacy Kill Switch (Instant Control)
            HStack(spacing: 8) {
                HStack(spacing: 5) {
                    Image(systemName: state.isPrivacyPaused ? "eye.slash.fill" : "eye.slash")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(state.isPrivacyPaused ? palette.amber : palette.inkSecondary)
                    Text("隐私暂停")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(palette.ink)
                }

                Spacer()

                if state.isPrivacyPaused {
                    Button {
                        state.setPrivacyPause(minutes: nil)
                    } label: {
                        Text("立即恢复")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(palette.amber)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4)
                            .background(palette.amber.opacity(0.14), in: Capsule())
                    }
                    .buttonStyle(.plain)
                } else {
                    HStack(spacing: 2) {
                        PauseSegmentButton(title: "15m", palette: palette) { state.setPrivacyPause(minutes: 15) }
                        PauseSegmentButton(title: "30m", palette: palette) { state.setPrivacyPause(minutes: 30) }
                        PauseSegmentButton(title: "1h", palette: palette) { state.setPrivacyPause(minutes: 60) }
                    }
                    .padding(2)
                    .background(palette.surfaceSubtle, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 7.5)
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(state.isPrivacyPaused ? palette.amber.opacity(0.4) : palette.hairline, lineWidth: 0.75)
            )

            // 2.5 Local Vault Quick Status & Blind-Delegate / Touch ID Strip (when Vault is initialized)
            if state.engineOnline && state.pulse.vault.initialized {
                let isUnlocked = vaultApprovals.vaultUnlocked || state.pulse.vault.unlocked
                let isBlindArmed = vaultApprovals.blindDelegateArmed || state.pulse.vault.blindDelegateArmed
                let vaultIcon = isUnlocked ? "lock.open.fill" : (isBlindArmed ? "lock.shield.fill" : "lock.fill")
                let vaultTone = (isUnlocked || isBlindArmed) ? palette.emerald : palette.inkMuted
                let vaultBadgeText = isUnlocked ? "已解锁" : (isBlindArmed ? "代用就绪" : "完全锁定")
                let vaultWatcherMeta = vaultWatcherBadgeMeta
                let vaultWatcherDegraded = vaultApprovals.watcherStatus != "active"
                let vaultBaseHelp = isUnlocked
                    ? "明文界面已解锁，Agent 非明文代用同步就绪"
                    : (isBlindArmed
                        ? "明文界面已锁定；Agent 可按你的对话授权执行非明文填表与命令注入"
                        : "明文界面与 Agent 非明文代用均已锁定")
                let vaultHelp = "\(vaultBaseHelp) · \(vaultWatcherMeta.detail)"
                let vaultBusy = vaultApprovals.isUnlockingVault || isUpdatingVaultDelegate
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 5) {
                    HStack(spacing: 4.5) {
                        Image(systemName: vaultIcon)
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle((isUnlocked || isBlindArmed) ? palette.emerald : palette.inkSecondary)
                        Text("Vault")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(palette.ink)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                        Text(vaultBadgeText)
                            .font(.system(size: 9.5, weight: .medium))
                            .foregroundStyle(vaultTone)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                            .padding(.horizontal, 5.5)
                            .padding(.vertical, 1.5)
                            .background(vaultTone.opacity(0.12), in: Capsule())
                    }
                    .help(vaultHelp)

                    Spacer(minLength: 4)

                    if isUnlocked {
                        Button {
                            Task {
                                isUpdatingVaultDelegate = true
                                defer { isUpdatingVaultDelegate = false }
                                let ok = await vaultApprovals.lockVault(fullLock: false)
                                if ok {
                                    state.pulse.vault.unlocked = false
                                }
                                state.periodicRefresh(mode: "full", checkSystemState: false)
                            }
                        } label: {
                            Text("锁定")
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(palette.inkSecondary)
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .padding(.horizontal, 7.5)
                                .padding(.vertical, 3.5)
                                .background(palette.surfaceSubtle, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(vaultBusy)
                        .help("锁定明文界面（保留 Agent 非明文代用就绪）")
                    } else if isBlindArmed {
                        Button {
                            Task {
                                isUpdatingVaultDelegate = true
                                defer { isUpdatingVaultDelegate = false }
                                let ok = await vaultApprovals.lockVault(fullLock: true)
                                if ok {
                                    state.pulse.vault.unlocked = false
                                    state.pulse.vault.blindDelegateArmed = false
                                }
                                state.periodicRefresh(mode: "full", checkSystemState: false)
                            }
                        } label: {
                            Text("暂停")
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(palette.inkSecondary)
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3.5)
                                .background(palette.surfaceSubtle, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(vaultBusy)
                        .help("完全锁定并暂停 Agent 非明文代用")

                        if vaultApprovals.hasKeychainPassphrase {
                            Button {
                                Task {
                                    let res = await vaultApprovals.unlockWithTouchID()
                                    if res.ok {
                                        state.pulse.vault.unlocked = true
                                        state.pulse.vault.blindDelegateArmed = true
                                        openWorkbench(route: "vault")
                                    }
                                    state.periodicRefresh(mode: "full", checkSystemState: false)
                                }
                            } label: {
                                HStack(spacing: 3) {
                                    Image(systemName: "touchid")
                                        .font(.system(size: 10, weight: .semibold))
                                    Text(vaultApprovals.isUnlockingVault ? "验证…" : "解锁")
                                        .font(.system(size: 10.5, weight: .semibold))
                                        .lineLimit(1)
                                        .fixedSize(horizontal: true, vertical: false)
                                }
                                .foregroundStyle(palette.accent)
                                .padding(.horizontal, 7.5)
                                .padding(.vertical, 3.5)
                                .background(palette.accent.opacity(0.13), in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .disabled(vaultBusy)
                            .help("使用 Touch ID 解锁明文界面")
                        }
                    } else if vaultApprovals.hasKeychainPassphrase {
                        Button {
                            Task {
                                isUpdatingVaultDelegate = true
                                defer { isUpdatingVaultDelegate = false }
                                let res = await vaultApprovals.enableBlindDelegate(passphrase: nil)
                                if res.ok {
                                    state.pulse.vault.blindDelegateArmed = true
                                }
                                state.periodicRefresh(mode: "full", checkSystemState: false)
                            }
                        } label: {
                            Text("恢复")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(palette.emerald)
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3.5)
                                .background(palette.emerald.opacity(0.13), in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(vaultBusy)
                        .help("经 Touch ID 恢复 Agent 非明文代用（明文界面保持锁定）")

                        Button {
                            Task {
                                let res = await vaultApprovals.unlockWithTouchID()
                                if res.ok {
                                    state.pulse.vault.unlocked = true
                                    state.pulse.vault.blindDelegateArmed = true
                                    openWorkbench(route: "vault")
                                }
                                state.periodicRefresh(mode: "full", checkSystemState: false)
                            }
                        } label: {
                            HStack(spacing: 3) {
                                Image(systemName: "touchid")
                                    .font(.system(size: 10, weight: .semibold))
                                Text(vaultApprovals.isUnlockingVault ? "验证…" : "解锁")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .lineLimit(1)
                                    .fixedSize(horizontal: true, vertical: false)
                            }
                            .foregroundStyle(palette.accent)
                            .padding(.horizontal, 7.5)
                            .padding(.vertical, 3.5)
                            .background(palette.accent.opacity(0.13), in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(vaultBusy)
                        .help("使用 Touch ID 解锁明文界面")
                    }

                    Button {
                        openWorkbench(route: "vault")
                    } label: {
                        Text("管理")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(palette.inkSecondary)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 3.5)
                            .background(palette.surfaceSubtle, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 11)
                    .padding(.vertical, 7)

                    if vaultWatcherDegraded {
                        Rectangle()
                            .fill(palette.hairline)
                            .frame(height: 0.5)
                        HStack(spacing: 5) {
                            Circle()
                                .fill(vaultWatcherMeta.color)
                                .frame(width: 5.5, height: 5.5)
                            Text("审批监听：\(vaultWatcherMeta.label)")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(vaultWatcherMeta.color)
                                .lineLimit(1)
                            Spacer(minLength: 4)
                            if !vaultApprovals.isWatching {
                                Button {
                                    state.ensureVaultApprovalWatcherRunning(forceWake: true)
                                } label: {
                                    Text("恢复监听")
                                        .font(.system(size: 9.5, weight: .semibold))
                                        .foregroundStyle(palette.accent)
                                        .padding(.horizontal, 6.5)
                                        .padding(.vertical, 2)
                                        .background(palette.accent.opacity(0.12), in: Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 11)
                        .padding(.vertical, 5)
                        .background(vaultWatcherMeta.color.opacity(0.06))
                        .help(vaultWatcherMeta.detail)
                    }
                }
                .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(
                            vaultWatcherDegraded ? vaultWatcherMeta.color.opacity(0.4) : palette.hairline,
                            lineWidth: 0.75
                        )
                )
            }

            // 3. Live Collector & Daemon Health Card
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Text("采集健康状态")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(palette.inkSecondary)
                    Spacer()
                    let badge = channelSummaryBadge
                    HStack(spacing: 4) {
                        Circle()
                            .fill(badge.color)
                            .frame(width: 5, height: 5)
                        Text(badge.text)
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(badge.color)
                    }
                }
                .padding(.horizontal, 11)
                .padding(.top, 8)
                .padding(.bottom, 6)

                Rectangle()
                    .fill(palette.hairline)
                    .frame(height: 0.5)

                let channels = state.pulse.channels.isEmpty ? Self.fallbackChannels : state.pulse.channels
                ForEach(Array(channels.enumerated()), id: \.element.id) { idx, ch in
                    let meta = channelHealthMeta(for: ch)
                    ChannelHealthRow(
                        label: ch.label,
                        tag: meta.tag,
                        dotColor: meta.dot,
                        todayCount: ch.today,
                        freshness: relativeTimeLabel(ch.lastTStart),
                        palette: palette
                    ) {
                        openWorkbench(route: ch.route)
                    }
                    if idx < channels.count - 1 || !state.pulse.pluginDaemons.isEmpty || state.pulse.enabledPluginCount > 0 {
                        Rectangle()
                            .fill(palette.hairline)
                            .frame(height: 0.5)
                            .padding(.leading, 26)
                    }
                }

                // Community plugin daemons (show explicit live/stopped status + 1-click Start if stopped)
                ForEach(Array(state.pulse.pluginDaemons.enumerated()), id: \.element.id) { idx, d in
                    PluginDaemonHealthRow(
                        daemon: d,
                        paused: state.isPrivacyPaused,
                        freshness: relativeTimeLabel(d.lastTStart),
                        palette: palette,
                        onOpen: { openWorkbench(route: "channels/\(d.source)") },
                        onStart: { state.startPluginDaemon(d.id) }
                    )
                    if idx < state.pulse.pluginDaemons.count - 1 {
                        Rectangle()
                            .fill(palette.hairline)
                            .frame(height: 0.5)
                            .padding(.leading, 26)
                    }
                }

                // If enabled plugins exist but none declare a daemon, show one quiet summary row
                if state.pulse.pluginDaemons.isEmpty && state.pulse.enabledPluginCount > 0 {
                    ChannelHealthRow(
                        label: "社区连接器",
                        tag: "\(state.pulse.enabledPluginCount) 已启用",
                        dotColor: state.isPrivacyPaused ? palette.amber : palette.emerald,
                        todayCount: state.pulse.pluginToday,
                        freshness: relativeTimeLabel(state.pulse.pluginLastTStart),
                        palette: palette
                    ) {
                        openWorkbench(route: "plugins")
                    }
                }
            }
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(palette.hairline, lineWidth: 0.75)
            )
            .shadow(color: Color.black.opacity(palette.isDark ? 0 : 0.035), radius: 2, y: 1)

            // 4. Agent MCP Connection Health Card
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 6) {
                    Text("Agent 连接")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(palette.inkSecondary)
                    Text("MCP")
                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                        .foregroundStyle(palette.inkMuted)
                        .padding(.horizontal, 4.5)
                        .padding(.vertical, 1)
                        .background(palette.surfaceSubtle, in: Capsule())

                    Spacer()

                    let agBadge = agentSummaryBadge
                    HStack(spacing: 4) {
                        Circle()
                            .fill(agBadge.color)
                            .frame(width: 5, height: 5)
                        Text(agBadge.text)
                            .font(.system(size: 10, weight: .medium))
                            .monospacedDigit()
                            .foregroundStyle(agBadge.color)
                    }

                    Button {
                        state.runAgentHandshakeTest()
                    } label: {
                        Text(state.isTestingMCP ? "探测中…" : "测握手")
                            .font(.system(size: 9.5, weight: .medium))
                            .foregroundStyle(palette.accent)
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 2)
                            .background(palette.accent.opacity(0.11), in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(state.isTestingMCP || !state.engineOnline)
                    .opacity(!state.engineOnline ? 0.45 : 1.0)
                }
                .padding(.horizontal, 11)
                .padding(.top, 8)
                .padding(.bottom, 6)

                Rectangle()
                    .fill(palette.hairline)
                    .frame(height: 0.5)

                let ag = state.pulse.agents
                if ag.remoteEnabled {
                    RemoteAgentHealthRow(
                        activeGrants: ag.remoteActiveGrants,
                        publicUrl: ag.remotePublicUrl,
                        palette: palette
                    ) {
                        openWorkbench(route: "agents")
                    }
                    Rectangle()
                        .fill(palette.hairline)
                        .frame(height: 0.5)
                        .padding(.leading, 26)
                }

                if state.pulse.loaded && !ag.binaryReady {
                    AgentEmptyStatusRow(
                        dotColor: palette.danger,
                        text: "MCP 二进制未就绪，请检查本地 runtime",
                        cta: "修复",
                        palette: palette
                    ) {
                        openWorkbench(route: "agents")
                    }
                } else if ag.clients.isEmpty {
                    if !ag.connectedNames.isEmpty {
                        AgentEmptyStatusRow(
                            dotColor: palette.emerald,
                            text: "本机已连 \(max(ag.connectedCount, ag.connectedNames.count)) 个 · \(ag.connectedNames.prefix(3).joined(separator: "、"))",
                            cta: "管理",
                            palette: palette
                        ) {
                            openWorkbench(route: "agents")
                        }
                    } else {
                        AgentEmptyStatusRow(
                            dotColor: palette.inkMuted,
                            text: ag.installedCount > 0
                                ? "发现 \(ag.installedCount) 个本机 AI 客户端可一键接入"
                                : "暂未检测到已接入的 AI 客户端",
                            cta: "去接入",
                            palette: palette
                        ) {
                            openWorkbench(route: "agents")
                        }
                    }
                } else {
                    let maxLocalRows = ag.remoteEnabled ? 3 : 4
                    ForEach(Array(ag.clients.prefix(maxLocalRows).enumerated()), id: \.element.id) { idx, cl in
                        AgentClientHealthRow(client: cl, palette: palette) {
                            openWorkbench(route: "agents")
                        }
                        if idx < min(ag.clients.count, maxLocalRows) - 1 {
                            Rectangle()
                                .fill(palette.hairline)
                                .frame(height: 0.5)
                                .padding(.leading, 26)
                        }
                    }
                }

                if let testRes = state.lastMCPTest {
                    Rectangle()
                        .fill(palette.hairline)
                        .frame(height: 0.5)
                    HStack(spacing: 6) {
                        Image(systemName: testRes.ok ? "checkmark.circle.fill" : "xmark.circle.fill")
                            .font(.system(size: 10))
                            .foregroundStyle(testRes.ok ? palette.emerald : palette.danger)
                        Text(
                            testRes.ok
                                ? "MCP 握手通过 · \(testRes.toolCount) 工具 · \(testRes.latencyMs)ms"
                                : "MCP 握手失败：\(testRes.error.isEmpty ? "请查看工作台" : testRes.error)"
                        )
                        .font(.system(size: 10))
                        .monospacedDigit()
                        .foregroundStyle(testRes.ok ? palette.emerald : palette.danger)
                        .lineLimit(1)
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 11)
                    .padding(.vertical, 5.5)
                    .background((testRes.ok ? palette.emerald : palette.danger).opacity(0.07))
                }
            }
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(
                        (state.pulse.loaded && !state.pulse.agents.binaryReady)
                            ? palette.danger.opacity(0.4)
                            : palette.hairline,
                        lineWidth: 0.75
                    )
            )

            // 5. Collapsible Resource Consumption Guard Card (1 line collapsed, expandable breakdown)
            if state.engineOnline && state.pulse.loaded {
                let res = state.pulse.resources
                let isAlert = res.level != "normal"
                VStack(alignment: .leading, spacing: 0) {
                    Button {
                        withAnimation(.easeInOut(duration: 0.16)) {
                            showResourceDetails.toggle()
                        }
                    } label: {
                        HStack(spacing: 6) {
                            Circle()
                                .fill(resourceColor)
                                .frame(width: 6, height: 6)
                            Text("资源")
                                .font(.system(size: 11, weight: .medium))
                                .foregroundStyle(palette.ink)
                            if state.lowPowerMode {
                                Text("省电降频")
                                    .font(.system(size: 9, weight: .medium))
                                    .foregroundStyle(palette.emerald)
                                    .padding(.horizontal, 5)
                                    .padding(.vertical, 1)
                                    .background(palette.emerald.opacity(0.12), in: Capsule())
                            }
                            Spacer(minLength: 4)
                            Text(
                                "CPU \(String(format: "%.1f%%", res.totalCpuPct)) · \(formatMB(res.totalRssMb)) · 库 \(formatMB(res.disk.dbMb))"
                            )
                            .font(.system(size: 10.5))
                            .monospacedDigit()
                            .foregroundStyle(isAlert ? resourceColor : palette.inkSecondary)
                            .lineLimit(1)
                            Image(systemName: showResourceDetails ? "chevron.up" : "chevron.down")
                                .font(.system(size: 8.5, weight: .semibold))
                                .foregroundStyle(palette.inkMuted)
                        }
                        .padding(.horizontal, 11)
                        .padding(.vertical, 7.5)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)

                    if isAlert && !res.warning.isEmpty && !showResourceDetails {
                        Rectangle()
                            .fill(palette.hairline)
                            .frame(height: 0.5)
                        HStack(spacing: 6) {
                            Text(res.warning)
                                .font(.system(size: 10))
                                .foregroundStyle(resourceColor)
                                .lineLimit(1)
                            Spacer(minLength: 0)
                            Text("展开排查")
                                .font(.system(size: 9.5, weight: .medium))
                                .foregroundStyle(palette.accent)
                        }
                        .padding(.horizontal, 11)
                        .padding(.vertical, 5)
                        .background(resourceColor.opacity(0.07))
                        .onTapGesture {
                            withAnimation(.easeInOut(duration: 0.16)) {
                                showResourceDetails = true
                            }
                        }
                    }

                    if showResourceDetails {
                        Rectangle()
                            .fill(palette.hairline)
                            .frame(height: 0.5)

                        VStack(alignment: .leading, spacing: 0) {
                            ForEach(Array(res.processes.enumerated()), id: \.element.id) { idx, proc in
                                let heavy = proc.cpuPct >= 15.0 || proc.rssMb >= 350.0
                                let busy = !proc.pluginId.isEmpty && state.busyPluginIds.contains(proc.pluginId)
                                HStack(spacing: 6) {
                                    Text(proc.label)
                                        .font(.system(size: 10.5, weight: .medium))
                                        .foregroundStyle(palette.ink)
                                        .lineLimit(1)
                                    if proc.kind == "core" && proc.count > 1 {
                                        Text("\(proc.count) 进程")
                                            .font(.system(size: 9))
                                            .foregroundStyle(palette.inkMuted)
                                    }
                                    Spacer(minLength: 4)
                                    Text("\(String(format: "%.1f%%", proc.cpuPct)) · \(formatMB(proc.rssMb))")
                                        .font(.system(size: 10))
                                        .monospacedDigit()
                                        .foregroundStyle(heavy ? palette.amber : palette.inkSecondary)

                                    if proc.kind == "plugin" && !proc.pluginId.isEmpty {
                                        Button(busy ? "…" : "重启") {
                                            state.restartPluginDaemon(proc.pluginId)
                                        }
                                        .font(.system(size: 9.5, weight: .medium))
                                        .foregroundStyle(palette.accent)
                                        .padding(.horizontal, 5.5)
                                        .padding(.vertical, 1.5)
                                        .background(palette.accent.opacity(0.11), in: Capsule())
                                        .buttonStyle(.plain)
                                        .disabled(busy)

                                        Button("停") {
                                            state.stopPluginDaemon(proc.pluginId)
                                        }
                                        .font(.system(size: 9.5, weight: .medium))
                                        .foregroundStyle(palette.danger)
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1.5)
                                        .background(palette.danger.opacity(0.10), in: Capsule())
                                        .buttonStyle(.plain)
                                        .disabled(busy)
                                    }
                                }
                                .padding(.horizontal, 11)
                                .padding(.vertical, 5.5)

                                if idx < res.processes.count - 1 {
                                    Rectangle()
                                        .fill(palette.hairline)
                                        .frame(height: 0.5)
                                        .padding(.leading, 11)
                                }
                            }

                            Rectangle()
                                .fill(palette.hairline)
                                .frame(height: 0.5)

                            HStack(spacing: 6) {
                                Text("磁盘")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(palette.inkSecondary)
                                Spacer(minLength: 4)
                                Text(diskBreakdownText(res.disk))
                                    .font(.system(size: 9.5))
                                    .monospacedDigit()
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(1)
                            }
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(palette.surfaceSubtle.opacity(0.6))
                        }
                    }
                }
                .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(isAlert ? resourceColor.opacity(0.45) : palette.hairline, lineWidth: 0.75)
                )
            }

            // 6. Live Proof-of-Life Tape (Recent Captured Items + 1-Click Privacy Lock)
            if !state.pulse.recent.isEmpty {
                VStack(alignment: .leading, spacing: 0) {
                    HStack {
                        Text("最近捕获")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(palette.inkSecondary)
                        Spacer()
                        Text("点锁即时切换私密")
                            .font(.system(size: 9.5))
                            .foregroundStyle(palette.inkMuted)
                    }
                    .padding(.horizontal, 11)
                    .padding(.top, 8)
                    .padding(.bottom, 6)

                    Rectangle()
                        .fill(palette.hairline)
                        .frame(height: 0.5)

                    ForEach(Array(state.pulse.recent.enumerated()), id: \.element.id) { idx, item in
                        RecentCaptureRow(
                            item: item,
                            freshness: relativeTimeLabel(item.tStart),
                            palette: palette,
                            onOpen: { openWorkbench(route: item.route) },
                            onTogglePrivacy: { state.toggleRecentEventPrivacy(item) }
                        )
                        if idx < state.pulse.recent.count - 1 {
                            Rectangle()
                                .fill(palette.hairline)
                                .frame(height: 0.5)
                                .padding(.leading, 30)
                        }
                    }
                }
                .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(palette.hairline, lineWidth: 0.75)
                )
            }

            // 5. Conditional Attention Notice (disappears completely when healthy & granted)
            if !state.engineOnline {
                NoticeBannerRow(
                    dotColor: palette.danger,
                    message: state.statusNote,
                    actionLabel: state.isRestartingEngine ? "重启中" : "重启",
                    palette: palette
                ) {
                    state.restartEngineNow()
                }
            } else if missingPermissionCount > 0 {
                NoticeBannerRow(
                    dotColor: palette.amber,
                    message: "\(missingPermissionCount) 项系统权限未开启（辅助功能 / 全盘 / 日历）",
                    actionLabel: "配置",
                    palette: palette
                ) {
                    openWindow(id: "permissions")
                    NSApp.activate(ignoringOtherApps: true)
                }
            }

            if let notice = state.updateCheckNotice, !notice.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: state.isCheckingUpdate ? "arrow.triangle.2.circlepath" : "info.circle")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(palette.accent)
                    Text(notice)
                        .font(.system(size: 10.5))
                        .foregroundStyle(palette.inkSecondary)
                        .lineLimit(1)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 5)
                .background(palette.surfaceSubtle, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            }

            // 6. Quiet Minimal Footer (1-time settings tucked inside native Menu)
            Rectangle()
                .fill(palette.hairline)
                .frame(height: 0.5)

            HStack(spacing: 8) {
                Menu {
                    Toggle("登录时自动启动", isOn: Binding(
                        get: { state.launchAtLogin },
                        set: { state.toggleLaunchAtLogin($0) }
                    ))
                    Divider()
                    Button("接入 Agent (MCP)") { openWorkbench(route: "agents") }
                    Button("加密资料库 (Vault)") { openWorkbench(route: "vault") }
                    Button("连接器市场") { openWorkbench(route: "plugins") }
                    Button("系统权限向导") {
                        openWindow(id: "permissions")
                        NSApp.activate(ignoringOtherApps: true)
                    }
                    Button("在浏览器中打开") { state.openInDefaultBrowser() }
                    Button(state.isCheckingUpdate ? "正在检查更新…" : "检查更新…") {
                        state.checkForUpdatesNow()
                    }
                    .disabled(state.isCheckingUpdate)
                    Button("反馈问题或建议…") { openWorkbench(route: "feedback") }
                    Divider()
                    if vaultApprovals.isWatching {
                        Button("Vault 审批监听：\(vaultWatcherBadgeMeta.label)") {}
                            .disabled(true)
                    } else {
                        Button("恢复 Vault 审批监听（\(vaultWatcherBadgeMeta.label)）") {
                            state.ensureVaultApprovalWatcherRunning(forceWake: true)
                        }
                    }
                    Button("重启本地引擎") { state.restartEngineNow() }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "gearshape")
                            .font(.system(size: 10.5, weight: .medium))
                        Text("更多")
                            .font(.system(size: 11, weight: .medium))
                    }
                    .foregroundStyle(palette.inkSecondary)
                }
                .menuStyle(.borderlessButton)
                .fixedSize()

                Spacer()

                if state.pulse.totalEvents > 0 {
                    Text("总库 \(state.pulse.totalEvents.formatted())")
                        .font(.system(size: 10))
                        .monospacedDigit()
                        .foregroundStyle(palette.inkMuted)
                }

                FooterGhostButton(icon: "bubble.left", title: "反馈", destructive: false, palette: palette) {
                    openWorkbench(route: "feedback")
                }

                FooterGhostButton(icon: "power", title: "退出", destructive: true, palette: palette) {
                    state.shutdown()
                    NSApp.terminate(nil)
                }
            }
        }
        .padding(13)
        .frame(width: 320)
        .background(palette.canvas)
        .onAppear {
            state.setPopoverVisible(true)
        }
        .onDisappear {
            state.setPopoverVisible(false)
        }
    }

    private static let fallbackChannels: [PulseChannelItem] = [
        PulseChannelItem(source: "window", label: "窗口焦点", today: 0, total: 0, lastTStart: 0, route: "channels/window"),
        PulseChannelItem(source: "clipboard", label: "剪贴板", today: 0, total: 0, lastTStart: 0, route: "channels/clipboard"),
        PulseChannelItem(source: "browser", label: "浏览器", today: 0, total: 0, lastTStart: 0, route: "channels/browser"),
        PulseChannelItem(source: "ai_chat", label: "AI / 语音", today: 0, total: 0, lastTStart: 0, route: "channels/ai_chat"),
    ]

    private func relativeTimeLabel(_ tsMs: Int64) -> String {
        guard tsMs > 0 else { return "暂无" }
        let deltaSec = max(0, Int(Date().timeIntervalSince1970) - Int(tsMs / 1000))
        if deltaSec < 90 { return "刚刚" }
        if deltaSec < 3600 { return "\(deltaSec / 60)m前" }
        if deltaSec < 86_400 { return "\(deltaSec / 3600)h前" }
        return "\(deltaSec / 86_400)d前"
    }

    private func formatMB(_ mb: Double) -> String {
        if mb >= 1024.0 {
            return String(format: "%.1f GB", mb / 1024.0)
        }
        if mb >= 10.0 {
            return "\(Int(mb.rounded())) MB"
        }
        return String(format: "%.1f MB", max(0, mb))
    }

    private func diskBreakdownText(_ d: PulseDiskUsage) -> String {
        var parts: [String] = ["核心 \(formatMB(d.coreMb))"]
        if d.modelsMb >= 10 { parts.append("模型 \(formatMB(d.modelsMb))") }
        if d.inboxMb >= 10 { parts.append("导入 \(formatMB(d.inboxMb))") }
        parts.append("总 \(formatMB(d.totalMb))")
        return parts.joined(separator: " · ")
    }
}

// MARK: - Micro-Components

private struct AppBrandBadge: View {
    let palette: MenuBarPalette

    var body: some View {
        Group {
            if let icon = NSApp.applicationIconImage {
                Image(nsImage: icon)
                    .resizable()
                    .interpolation(.high)
                    .scaledToFit()
            } else {
                Image(systemName: "square.stack.3d.up.fill")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(palette.ink)
            }
        }
        .frame(width: 30, height: 30)
        .clipShape(RoundedRectangle(cornerRadius: 7.5, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 7.5, style: .continuous)
                .stroke(palette.hairline, lineWidth: 0.5)
        )
    }
}

private struct IconCircleButton: View {
    let icon: String
    let spinning: Bool
    let disabled: Bool
    let tooltip: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(hovered && !disabled ? palette.ink : palette.inkSecondary)
                .rotationEffect(.degrees(spinning ? 360 : 0))
                .animation(
                    spinning ? .linear(duration: 1.0).repeatForever(autoreverses: false) : .default,
                    value: spinning
                )
                .frame(width: 26, height: 26)
                .background(
                    hovered && !disabled ? palette.hover : palette.surfaceSubtle,
                    in: RoundedRectangle(cornerRadius: 7, style: .continuous)
                )
                .opacity(disabled ? 0.45 : 1.0)
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .onHover { hovered = $0 }
        .help(tooltip)
    }
}

private struct PrimaryPillButton: View {
    let title: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(palette.ctaInk)
                .padding(.horizontal, 11)
                .padding(.vertical, 5.5)
                .background(
                    palette.ctaFill.opacity(hovered ? 0.85 : 1.0),
                    in: RoundedRectangle(cornerRadius: 7.5, style: .continuous)
                )
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

private struct ChannelHealthRow: View {
    let label: String
    let tag: String
    let dotColor: Color
    let todayCount: Int
    let freshness: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 6, height: 6)

                Text(label)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(palette.ink)

                Text(tag)
                    .font(.system(size: 9.5, weight: .medium))
                    .foregroundStyle(palette.inkMuted)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1.5)
                    .background(palette.surfaceSubtle, in: Capsule())

                Spacer(minLength: 4)

                HStack(spacing: 4) {
                    if todayCount > 0 {
                        Text("+\(todayCount)")
                            .font(.system(size: 11, weight: .medium))
                            .monospacedDigit()
                            .foregroundStyle(palette.ink)
                        Text("·")
                            .font(.system(size: 10))
                            .foregroundStyle(palette.inkMuted)
                    }
                    Text(freshness)
                        .font(.system(size: 10.5))
                        .monospacedDigit()
                        .foregroundStyle(palette.inkSecondary)
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 6.5)
            .background(hovered ? palette.hover : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

private struct PluginDaemonHealthRow: View {
    let daemon: PulseDaemonItem
    let paused: Bool
    let freshness: String
    let palette: MenuBarPalette
    let onOpen: () -> Void
    let onStart: () -> Void
    @State private var hovered = false

    private var dotColor: Color {
        if paused { return palette.amber }
        return daemon.running ? palette.emerald : palette.amber
    }

    var body: some View {
        HStack(spacing: 8) {
            Button(action: onOpen) {
                HStack(spacing: 8) {
                    Circle()
                        .fill(dotColor)
                        .frame(width: 6, height: 6)

                    Text(daemon.name)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(palette.ink)
                        .lineLimit(1)

                    Text(daemon.running ? "守护中" : "已停止")
                        .font(.system(size: 9.5, weight: .medium))
                        .foregroundStyle(daemon.running ? palette.inkMuted : palette.amber)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(
                            daemon.running ? palette.surfaceSubtle : palette.amber.opacity(0.13),
                            in: Capsule()
                        )

                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if daemon.running {
                HStack(spacing: 4) {
                    if daemon.today > 0 {
                        Text("+\(daemon.today)")
                            .font(.system(size: 11, weight: .medium))
                            .monospacedDigit()
                            .foregroundStyle(palette.ink)
                        Text("·")
                            .font(.system(size: 10))
                            .foregroundStyle(palette.inkMuted)
                    }
                    Text(freshness)
                        .font(.system(size: 10.5))
                        .monospacedDigit()
                        .foregroundStyle(palette.inkSecondary)
                }
            } else {
                Button("启动", action: onStart)
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(palette.accent)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 2.5)
                    .background(palette.accent.opacity(0.12), in: Capsule())
                    .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 6.5)
        .background(hovered ? palette.hover : Color.clear)
        .onHover { hovered = $0 }
    }
}

private struct AgentClientHealthRow: View {
    let client: PulseAgentClient
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Circle()
                    .fill(client.live ? palette.emerald : palette.emerald.opacity(0.45))
                    .frame(width: 6, height: 6)

                Text(client.name)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(palette.ink)
                    .lineLimit(1)

                Spacer(minLength: 4)

                if client.live {
                    Text(client.sessions > 1 ? "实时已连 · \(client.sessions) 会话" : "实时已连")
                        .font(.system(size: 10, weight: .medium))
                        .monospacedDigit()
                        .foregroundStyle(palette.emerald)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1.5)
                        .background(palette.emerald.opacity(0.12), in: Capsule())
                } else {
                    Text("已配置 · 待命")
                        .font(.system(size: 10.5))
                        .foregroundStyle(palette.inkSecondary)
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 6)
            .background(hovered ? palette.hover : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

private struct RemoteAgentHealthRow: View {
    let activeGrants: Int
    let publicUrl: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    private var shortHost: String {
        guard !publicUrl.isEmpty, let url = URL(string: publicUrl), let host = url.host, !host.isEmpty else {
            return "Remote MCP"
        }
        return host
    }

    var body: some View {
        Button(action: action) {
            HStack(spacing: 7) {
                Image(systemName: "globe")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(palette.accent)
                    .frame(width: 10)

                Text("云端在线 · \(activeGrants) 授权")
                    .font(.system(size: 10.5, weight: .semibold))
                    .monospacedDigit()
                    .foregroundStyle(palette.accent)
                    .padding(.horizontal, 6.5)
                    .padding(.vertical, 1.5)
                    .background(palette.accent.opacity(0.12), in: Capsule())

                Spacer(minLength: 4)

                Text(shortHost)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(palette.inkSecondary)
                    .lineLimit(1)
                    .truncationMode(.middle)

                Image(systemName: "chevron.right")
                    .font(.system(size: 8.5, weight: .semibold))
                    .foregroundStyle(palette.inkMuted)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 6)
            .background(hovered ? palette.hover : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
        .help(publicUrl.isEmpty ? "管理云端 Remote MCP 连接与授权" : publicUrl)
    }
}

private struct AgentEmptyStatusRow: View {
    let dotColor: Color
    let text: String
    let cta: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 6, height: 6)
                Text(text)
                    .font(.system(size: 11))
                    .foregroundStyle(palette.inkSecondary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                HStack(spacing: 2) {
                    Text(cta)
                        .font(.system(size: 10.5, weight: .medium))
                    Image(systemName: "chevron.right")
                        .font(.system(size: 8.5, weight: .semibold))
                }
                .foregroundStyle(palette.accent)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 7)
            .background(hovered ? palette.hover : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

private struct RecentCaptureRow: View {
    let item: PulseRecentItem
    let freshness: String
    let palette: MenuBarPalette
    let onOpen: () -> Void
    let onTogglePrivacy: () -> Void
    @State private var hovered = false

    private var sourceIcon: String {
        switch item.source {
        case "browser": return "globe"
        case "clipboard": return "doc.on.clipboard"
        case "window": return "macwindow"
        case "ai_chat": return "sparkles"
        case "voice": return "waveform"
        case "calendar.local": return "calendar"
        default: return "puzzlepiece.extension"
        }
    }

    var body: some View {
        HStack(spacing: 8) {
            Button(action: onOpen) {
                HStack(spacing: 8) {
                    Image(systemName: sourceIcon)
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(palette.inkMuted)
                        .frame(width: 14)

                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.title)
                            .font(.system(size: 11, weight: item.masked ? .regular : .medium))
                            .foregroundStyle(item.masked ? palette.inkSecondary : palette.ink)
                            .lineLimit(1)
                        Text("\(item.sourceLabel) · \(freshness)")
                            .font(.system(size: 9.5))
                            .monospacedDigit()
                            .foregroundStyle(palette.inkMuted)
                    }

                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            Button(action: onTogglePrivacy) {
                Image(systemName: item.isLocalOnly ? "lock.fill" : "lock.open")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(item.isLocalOnly ? palette.amber : palette.inkMuted)
                    .frame(width: 22, height: 22)
                    .background(
                        item.isLocalOnly
                            ? palette.amber.opacity(0.13)
                            : (hovered ? palette.surfaceSubtle : Color.clear),
                        in: RoundedRectangle(cornerRadius: 6, style: .continuous)
                    )
            }
            .buttonStyle(.plain)
            .help(item.isLocalOnly ? "仅本机私密（点击放行给 Agent）" : "已放行 Agent（点击立刻锁回仅本机）")
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 6)
        .background(hovered ? palette.hover : Color.clear)
        .onHover { hovered = $0 }
    }
}

private struct ReleaseUpdateBanner: View {
    let update: PulseAppUpdate
    let palette: MenuBarPalette
    let onUpdateNow: () -> Void
    let onOpenNotes: () -> Void
    let onDismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 6) {
                Image(systemName: "arrow.up.circle.fill")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(palette.accent)

                Text("发现新版本 \(update.latestVersion)")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(palette.ink)
                    .lineLimit(1)

                Spacer(minLength: 4)

                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.system(size: 9.5, weight: .semibold))
                        .foregroundStyle(palette.inkMuted)
                        .frame(width: 18, height: 18)
                }
                .buttonStyle(.plain)
                .help("忽略此版本")
            }

            if !update.releaseNotes.isEmpty {
                Text(update.releaseNotes)
                    .font(.system(size: 10.5))
                    .foregroundStyle(palette.inkSecondary)
                    .lineLimit(2)
            }

            HStack(spacing: 6) {
                Button(action: onUpdateNow) {
                    Text("立即更新")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(palette.ctaInk)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(palette.ctaFill, in: Capsule())
                }
                .buttonStyle(.plain)

                Button(action: onOpenNotes) {
                    Text("更新详情")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(palette.inkSecondary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(palette.surfaceSubtle, in: Capsule())
                }
                .buttonStyle(.plain)

                Spacer(minLength: 0)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(palette.surface)
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .strokeBorder(palette.accent.opacity(0.32), lineWidth: 1)
                )
        )
    }
}

private struct NoticeBannerRow: View {
    let dotColor: Color
    let message: String
    let actionLabel: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 7) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 6, height: 6)
                Text(message)
                    .font(.system(size: 10.5))
                    .foregroundStyle(palette.inkSecondary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                HStack(spacing: 2) {
                    Text(actionLabel)
                        .font(.system(size: 10.5, weight: .medium))
                    Image(systemName: "chevron.right")
                        .font(.system(size: 8.5, weight: .semibold))
                }
                .foregroundStyle(palette.accent)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(
                hovered ? dotColor.opacity(0.12) : dotColor.opacity(0.07),
                in: RoundedRectangle(cornerRadius: 8.5, style: .continuous)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                    .stroke(dotColor.opacity(0.2), lineWidth: 0.5)
            )
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

private struct PauseSegmentButton: View {
    let title: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 10.5, weight: .medium))
                .monospacedDigit()
                .foregroundStyle(hovered ? palette.ink : palette.inkSecondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 3.5)
                .background(
                    hovered ? palette.surface : Color.clear,
                    in: RoundedRectangle(cornerRadius: 5.5, style: .continuous)
                )
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

private struct FooterGhostButton: View {
    let icon: String
    let title: String
    let destructive: Bool
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Image(systemName: icon)
                    .font(.system(size: 10, weight: .medium))
                Text(title)
                    .font(.system(size: 11, weight: .medium))
            }
            .foregroundStyle(hovered ? (destructive ? palette.danger : palette.ink) : palette.inkSecondary)
            .padding(.horizontal, 7)
            .padding(.vertical, 3.5)
            .background(
                hovered ? (destructive ? palette.danger.opacity(0.10) : palette.hover) : Color.clear,
                in: RoundedRectangle(cornerRadius: 6, style: .continuous)
            )
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

// MARK: - Permissions Guide Window

struct PermissionsWindowView: View {
    @ObservedObject var state: AppState
    @Environment(\.colorScheme) private var colorScheme
    private let signingStatus = PermissionsManager.signingStatus()

    private var palette: MenuBarPalette {
        MenuBarPalette(isDark: colorScheme == .dark)
    }

    private var signingBadgeText: String {
        switch signingStatus {
        case .teamSigned: return "证书签名"
        case .adHoc: return "临时签名"
        case .unknown: return "签名未知"
        }
    }

    private var signingBadgeColor: Color {
        switch signingStatus {
        case .teamSigned: return palette.emerald
        case .adHoc: return palette.amber
        case .unknown: return palette.inkSecondary
        }
    }

    private var signingBadgeHelp: String {
        switch signingStatus {
        case .teamSigned: return "已使用开发证书签名，后续使用同一签名身份重编时可保留系统权限"
        case .adHoc: return "当前为临时签名（ad-hoc），每次重新编译后 macOS 会要求重新授权"
        case .unknown: return "暂无法读取当前应用签名信息，若更新后权限失效请在系统设置中重新勾选"
        }
    }

    private var signingHintText: String {
        switch signingStatus {
        case .teamSigned:
            return "若系统设置中已开启但此处仍显示未开启，说明系统缓存了旧签名的授权条目：请在系统设置里选中 Raw Memory，点左下角「-」移除后重新勾选一次；此后使用同一证书重编将保留授权。"
        case .adHoc:
            return "当前为临时签名构建，每次重编后旧授权都会失效。建议使用同一开发证书重新安装（make app-install），或在系统设置中移除旧条目后重新勾选。"
        case .unknown:
            return "若系统设置中已开启但此处仍显示未开启，请在系统设置里选中 Raw Memory 点左下角「-」移除后重新勾选一次。"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 8) {
                    Text("系统权限与采集引导")
                        .font(.system(size: 16.5, weight: .semibold))
                        .foregroundStyle(palette.ink)
                    Text(state.isAppOwnedEngine ? "应用托管" : "外部服务")
                        .font(.system(size: 10.5, weight: .medium))
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(
                            (state.isAppOwnedEngine ? palette.emerald : palette.inkSecondary).opacity(0.14),
                            in: Capsule()
                        )
                        .foregroundStyle(state.isAppOwnedEngine ? palette.emerald : palette.inkSecondary)
                    Text(signingBadgeText)
                        .font(.system(size: 10.5, weight: .medium))
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(signingBadgeColor.opacity(0.13), in: Capsule())
                        .foregroundStyle(signingBadgeColor)
                        .help(signingBadgeHelp)
                }
                Text("本地工作台与采集器均作为 Raw Memory 子进程运行，系统权限授权统一归属 Raw Memory。")
                    .font(.system(size: 12))
                    .foregroundStyle(palette.inkSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            VStack(spacing: 8) {
                PermissionCard(
                    icon: "calendar",
                    title: "日历（只读）",
                    subtitle: "通过原生 EventKit 只读同步近期与未来日程至本地 calendar.local（默认仅本机私密）。",
                    granted: state.permissions.calendar,
                    buttonTitle: state.permissions.calendarState == "not_determined" ? "立即授权" : "打开设置",
                    palette: palette
                ) {
                    state.requestOrOpenCalendarPermission()
                }

                PermissionCard(
                    icon: "checklist",
                    title: "提醒事项（只读）",
                    subtitle: "通过原生 EventKit 只读归档未完成待办提醒至本地上下文。",
                    granted: state.permissions.reminders,
                    buttonTitle: state.permissions.remindersState == "not_determined" ? "立即授权" : "打开设置",
                    palette: palette
                ) {
                    state.requestOrOpenRemindersPermission()
                }

                PermissionCard(
                    icon: "macwindow",
                    title: "辅助功能（可选）",
                    subtitle: "用于精准识别前台窗口标题，自动过滤密码管理器与无痕窗口。",
                    granted: state.permissions.accessibility,
                    buttonTitle: "前往授权",
                    palette: palette
                ) {
                    PermissionsManager.requestAccessibility()
                }

                PermissionCard(
                    icon: "externaldrive.badge.checkmark",
                    title: "完全磁盘访问（可选）",
                    subtitle: "解锁 Safari 浏览历史只读同步及本地导出目录扫描。",
                    granted: state.permissions.fullDiskAccess,
                    buttonTitle: "打开设置",
                    palette: palette
                ) {
                    PermissionsManager.openFullDiskAccessSettings()
                }
            }

            if !state.permissions.accessibility || !state.permissions.fullDiskAccess {
                HStack(alignment: .top, spacing: 7) {
                    Image(systemName: "info.circle")
                        .font(.system(size: 11.5))
                        .foregroundStyle(palette.inkMuted)
                        .padding(.top, 1)
                    Text(signingHintText)
                        .font(.system(size: 11))
                        .foregroundStyle(palette.inkSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 11)
                .padding(.vertical, 8.5)
                .background(palette.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8.5, style: .continuous))
            }

            HStack {
                Text("app.rawmemory.desktop · 127.0.0.1:\(String(state.engine.port))")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(palette.inkMuted)
                Spacer()
                PrimaryPillButton(title: "重新检测权限", palette: palette) {
                    state.refreshPermissions()
                }
            }
        }
        .padding(20)
        .frame(width: 520)
        .background(palette.canvas)
        .onAppear {
            NSApp.setActivationPolicy(.regular)
            NSApp.activate(ignoringOtherApps: true)
            state.refreshPermissions()
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            state.refreshPermissions()
        }
        .onDisappear {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                let hasVisible = NSApp.windows.contains { $0.isVisible && $0.level == .normal && !$0.title.isEmpty }
                if !hasVisible {
                    NSApp.setActivationPolicy(.accessory)
                }
            }
        }
    }
}

private struct PermissionCard: View {
    let icon: String
    let title: String
    let subtitle: String
    let granted: Bool
    let buttonTitle: String
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 16, weight: .medium))
                .foregroundStyle(granted ? palette.emerald : palette.inkSecondary)
                .frame(width: 34, height: 34)
                .background(
                    (granted ? palette.emerald.opacity(0.12) : palette.surfaceSubtle),
                    in: RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                )

            VStack(alignment: .leading, spacing: 2.5) {
                HStack(spacing: 6) {
                    Text(title)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(palette.ink)
                    Text(granted ? "已授权" : "未开启")
                        .font(.system(size: 10, weight: .medium))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1.5)
                        .background(
                            (granted ? palette.emerald : palette.amber).opacity(0.13),
                            in: Capsule()
                        )
                        .foregroundStyle(granted ? palette.emerald : palette.amber)
                }
                Text(subtitle)
                    .font(.system(size: 11.5))
                    .foregroundStyle(palette.inkSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Spacer(minLength: 8)

            Button(action: action) {
                Text(granted ? "设置" : buttonTitle)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(palette.ink)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(
                        hovered ? palette.hover : palette.surfaceSubtle,
                        in: RoundedRectangle(cornerRadius: 7, style: .continuous)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .stroke(palette.hairline, lineWidth: 0.75)
                    )
            }
            .buttonStyle(.plain)
            .onHover { hovered = $0 }
        }
        .padding(12)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 10.5, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10.5, style: .continuous)
                .stroke(palette.hairline, lineWidth: 0.75)
        )
    }
}
