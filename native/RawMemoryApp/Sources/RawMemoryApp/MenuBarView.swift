import AppKit
import SwiftUI

// MARK: - Adaptive Quiet-macOS Palette (matches Workbench design tokens, avoids muddy vibrancy)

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
        isDark ? Color.white.opacity(0.095) : Color.black.opacity(0.065)
    }

    var hairline: Color {
        isDark ? Color.white.opacity(0.085) : Color.black.opacity(0.08)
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
            : Color(red: 0.580, green: 0.580, blue: 0.624)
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

// MARK: - Menu Bar Popover

struct MenuBarView: View {
    @ObservedObject var state: AppState
    @Environment(\.openWindow) private var openWindow
    @Environment(\.colorScheme) private var colorScheme

    private var palette: MenuBarPalette {
        MenuBarPalette(isDark: colorScheme == .dark)
    }

    private var statusColor: Color {
        if state.isPrivacyPaused { return palette.amber }
        return state.engineOnline ? palette.emerald : palette.danger
    }

    private var headerSubtitle: String {
        if state.isPrivacyPaused {
            let mins = max(1, Int(ceil((state.pausedUntil?.timeIntervalSinceNow ?? 0) / 60.0)))
            return "隐私暂停中 · 剩余 \(mins) 分钟"
        }
        if !state.engineOnline {
            return "本地引擎未就绪"
        }
        return "\(state.counts.total.formatted()) 条上下文 · 本地运行中"
    }

    private var grantedPermCount: Int {
        [state.permissions.accessibility, state.permissions.fullDiskAccess, state.permissions.calendar]
            .filter { $0 }
            .count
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

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            // 1. Header: Brand Icon + Live Status + Primary Pill CTA
            HStack(spacing: 10) {
                ZStack(alignment: .bottomTrailing) {
                    AppBrandBadge(palette: palette)
                    Circle()
                        .fill(statusColor)
                        .frame(width: 8, height: 8)
                        .overlay(
                            Circle()
                                .stroke(palette.canvas, lineWidth: 1.8)
                        )
                        .offset(x: 2, y: 2)
                }

                VStack(alignment: .leading, spacing: 1.5) {
                    Text("Raw Memory")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(palette.ink)
                    Text(headerSubtitle)
                        .font(.system(size: 11))
                        .monospacedDigit()
                        .foregroundStyle(state.isPrivacyPaused ? palette.amber : palette.inkSecondary)
                        .lineLimit(1)
                }

                Spacer(minLength: 4)

                PrimaryPillButton(title: "打开工作台", palette: palette) {
                    openWorkbench()
                }
            }
            .padding(.bottom, 2)

            // 2. Quiet Monochrome Telemetry Strip (clickable jump to channel)
            HStack(spacing: 0) {
                TelemetryCell(label: "浏览器", value: state.counts.browser, palette: palette) {
                    openWorkbench(route: "channels/browser")
                }
                VerticalHairline(color: palette.hairline)
                TelemetryCell(label: "剪贴板", value: state.counts.clipboard, palette: palette) {
                    openWorkbench(route: "channels/clipboard")
                }
                VerticalHairline(color: palette.hairline)
                TelemetryCell(label: "AI/语音", value: state.counts.aiChat + state.counts.voice, palette: palette) {
                    openWorkbench(route: "channels/ai_chat")
                }
                VerticalHairline(color: palette.hairline)
                TelemetryCell(label: "连接器", value: state.counts.plugins, palette: palette) {
                    openWorkbench(route: "plugins")
                }
            }
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(palette.hairline, lineWidth: 0.75)
            )
            .shadow(color: Color.black.opacity(palette.isDark ? 0 : 0.04), radius: 2, y: 1)

            // 3. Quick Actions (2 sleek surface tiles)
            HStack(spacing: 8) {
                ActionTileButton(
                    icon: "arrow.triangle.2.circlepath",
                    title: state.isSyncing ? "正在同步…" : "同步基础来源",
                    isSpinning: state.isSyncing,
                    disabled: state.isSyncing,
                    palette: palette
                ) {
                    state.syncAllChannelsNow()
                }

                ActionTileButton(
                    icon: "puzzlepiece.extension",
                    title: "连接器市场",
                    isSpinning: false,
                    disabled: false,
                    palette: palette
                ) {
                    openWorkbench(route: "plugins")
                }
            }

            // 4. Compact Permissions Group Card
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .center) {
                    HStack(spacing: 5) {
                        Text("系统权限")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(palette.inkSecondary)
                        Text("\(grantedPermCount)/3")
                            .font(.system(size: 10, weight: .medium))
                            .monospacedDigit()
                            .foregroundStyle(grantedPermCount == 3 ? palette.emerald : palette.inkMuted)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(palette.surfaceSubtle, in: Capsule())
                    }
                    Spacer()
                    GhostTextButton(title: "向导", trailingChevron: true, tint: palette.accent, palette: palette) {
                        openWindow(id: "permissions")
                        NSApp.activate(ignoringOtherApps: true)
                    }
                }

                HStack(spacing: 6) {
                    PermissionChip(title: "辅助功能", granted: state.permissions.accessibility, palette: palette) {
                        PermissionsManager.requestAccessibility()
                    }
                    PermissionChip(title: "全盘访问", granted: state.permissions.fullDiskAccess, palette: palette) {
                        PermissionsManager.openFullDiskAccessSettings()
                    }
                    PermissionChip(title: "日历", granted: state.permissions.calendar, palette: palette) {
                        state.requestOrOpenCalendarPermission()
                    }
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 9)
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(palette.hairline, lineWidth: 0.75)
            )

            // 5. Privacy Pause Segmented Bar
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
                    .stroke(state.isPrivacyPaused ? palette.amber.opacity(0.35) : palette.hairline, lineWidth: 0.75)
            )

            // 6. Conditional Error / Sync Banner (only shown when attention is needed)
            if !state.engineOnline || state.isSyncing {
                HStack(spacing: 6) {
                    Circle()
                        .fill(state.engineOnline ? palette.accent : palette.danger)
                        .frame(width: 6, height: 6)
                    Text(state.statusNote)
                        .font(.system(size: 10.5))
                        .foregroundStyle(palette.inkSecondary)
                        .lineLimit(2)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(
                    (state.engineOnline ? palette.accent : palette.danger).opacity(0.08),
                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                )
            }

            // 7. Quiet Unified Footer
            Rectangle()
                .fill(palette.hairline)
                .frame(height: 0.75)
                .padding(.top, 1)

            HStack(spacing: 8) {
                HStack(spacing: 6) {
                    Toggle("", isOn: Binding(
                        get: { state.launchAtLogin },
                        set: { state.toggleLaunchAtLogin($0) }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.mini)
                    Text("开机自启")
                        .font(.system(size: 11))
                        .foregroundStyle(palette.inkSecondary)
                }

                Spacer()

                FooterGhostButton(icon: "arrow.up.right.square", title: "浏览器", destructive: false, palette: palette) {
                    state.openInDefaultBrowser()
                }

                FooterGhostButton(icon: "power", title: "退出", destructive: true, palette: palette) {
                    state.shutdown()
                    NSApp.terminate(nil)
                }
            }
        }
        .padding(14)
        .frame(width: 318)
        .background(palette.canvas)
        .onAppear {
            state.periodicRefresh()
        }
    }
}

// MARK: - Refined Micro-Components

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
                    palette.ctaFill.opacity(hovered ? 0.86 : 1.0),
                    in: RoundedRectangle(cornerRadius: 7.5, style: .continuous)
                )
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

private struct VerticalHairline: View {
    let color: Color
    var body: some View {
        Rectangle()
            .fill(color)
            .frame(width: 0.75)
            .padding(.vertical, 9)
    }
}

private struct TelemetryCell: View {
    let label: String
    let value: Int
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            VStack(spacing: 2) {
                Text(compact(value))
                    .font(.system(size: 14, weight: .semibold, design: .rounded))
                    .monospacedDigit()
                    .foregroundStyle(palette.ink)
                Text(label)
                    .font(.system(size: 10))
                    .foregroundStyle(palette.inkSecondary)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 9)
            .background(hovered ? palette.hover : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }

    private func compact(_ n: Int) -> String {
        if n >= 10_000 {
            return String(format: "%.1fw", Double(n) / 10_000.0)
        }
        return n.formatted()
    }
}

private struct ActionTileButton: View {
    let icon: String
    let title: String
    let isSpinning: Bool
    let disabled: Bool
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(palette.inkSecondary)
                    .rotationEffect(.degrees(isSpinning ? 360 : 0))
                    .animation(
                        isSpinning ? .linear(duration: 1.0).repeatForever(autoreverses: false) : .default,
                        value: isSpinning
                    )
                Text(title)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(palette.ink)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 7.5)
            .padding(.horizontal, 8)
            .background(
                hovered && !disabled ? palette.hover : palette.surface,
                in: RoundedRectangle(cornerRadius: 8.5, style: .continuous)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                    .stroke(palette.hairline, lineWidth: 0.75)
            )
            .opacity(disabled ? 0.55 : 1.0)
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .onHover { hovered = $0 }
    }
}

private struct PermissionChip: View {
    let title: String
    let granted: Bool
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Circle()
                    .fill(granted ? palette.emerald : palette.amber.opacity(0.85))
                    .frame(width: 5.5, height: 5.5)
                Text(title)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(granted ? palette.ink : palette.inkSecondary)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 5.5)
            .padding(.horizontal, 6)
            .background(
                hovered ? palette.hover : palette.surfaceSubtle,
                in: RoundedRectangle(cornerRadius: 7, style: .continuous)
            )
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
        .help(granted ? "\(title)已授权" : "点击前往系统设置开启\(title)权限")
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

private struct GhostTextButton: View {
    let title: String
    let trailingChevron: Bool
    let tint: Color
    let palette: MenuBarPalette
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 2) {
                Text(title)
                    .font(.system(size: 11, weight: .medium))
                if trailingChevron {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 8.5, weight: .semibold))
                }
            }
            .foregroundStyle(tint.opacity(hovered ? 0.72 : 1.0))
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
                    .font(.system(size: 10.5, weight: .medium))
                Text(title)
                    .font(.system(size: 11, weight: .medium))
            }
            .foregroundStyle(hovered ? (destructive ? palette.danger : palette.ink) : palette.inkSecondary)
            .padding(.horizontal, 7)
            .padding(.vertical, 4)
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

    private var palette: MenuBarPalette {
        MenuBarPalette(isDark: colorScheme == .dark)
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
                }
                Text("本地工作台与采集器均作为 Raw Memory 子进程运行，系统权限授权统一归属 Raw Memory。")
                    .font(.system(size: 12))
                    .foregroundStyle(palette.inkSecondary)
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

            HStack {
                Text("app.rawmemory.desktop · 127.0.0.1:\(state.engine.port)")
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
