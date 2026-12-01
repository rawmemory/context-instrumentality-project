import AppKit
import SwiftUI

struct MenuBarView: View {
    @ObservedObject var state: AppState
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Header
            HStack(spacing: 10) {
                Circle()
                    .fill(state.isPrivacyPaused ? Color.orange : (state.engineOnline ? Color.green : Color.red))
                    .frame(width: 9, height: 9)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Raw Memory")
                        .font(.system(size: 14, weight: .semibold))
                    Text(state.menuBarSubtitle)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button("打开工作台") {
                    openWindow(id: "workbench")
                    NSApp.activate(ignoringOtherApps: true)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
            }

            // Channel Telemetry Grid (100% platform-neutral)
            HStack(spacing: 8) {
                StatBadge(label: "浏览器", value: state.counts.browser, accent: .blue)
                StatBadge(label: "剪贴板", value: state.counts.clipboard, accent: .purple)
                StatBadge(label: "AI/语音", value: state.counts.aiChat + state.counts.voice, accent: .teal)
                StatBadge(label: "连接器", value: state.counts.plugins, accent: .green)
            }

            Divider()

            // Quick Actions
            HStack(spacing: 6) {
                Button {
                    state.syncAllChannelsNow()
                } label: {
                    Label(state.isSyncing ? "同步中…" : "立即同步基础来源", systemImage: "arrow.triangle.2.circlepath")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(state.isSyncing)

                Button {
                    openWindow(id: "workbench")
                    NSApp.activate(ignoringOtherApps: true)
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) {
                        NotificationCenter.default.post(name: .rawMemoryNavigateRoute, object: "plugins")
                    }
                } label: {
                    Label("连接器市场", systemImage: "puzzlepiece.extension")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }

            Divider()

            // Core macOS Permissions Row
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("macOS 原生权限（统一归属 Raw Memory）")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("权限向导") {
                        openWindow(id: "permissions")
                        NSApp.activate(ignoringOtherApps: true)
                    }
                    .buttonStyle(.link)
                    .font(.system(size: 11))
                }
                HStack(spacing: 6) {
                    PermissionPill(title: "辅助功能", granted: state.permissions.accessibility) {
                        PermissionsManager.requestAccessibility()
                    }
                    PermissionPill(title: "全盘访问", granted: state.permissions.fullDiskAccess) {
                        PermissionsManager.openFullDiskAccessSettings()
                    }
                    PermissionPill(title: "日历", granted: state.permissions.calendar) {
                        state.requestOrOpenCalendarPermission()
                    }
                }
            }

            Divider()

            // Privacy Pause Quick Controls
            HStack(spacing: 6) {
                Text("隐私暂停")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                Spacer()
                if state.isPrivacyPaused {
                    Button("立即恢复") { state.setPrivacyPause(minutes: nil) }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.mini)
                } else {
                    Button("15分") { state.setPrivacyPause(minutes: 15) }
                        .buttonStyle(.bordered).controlSize(.mini)
                    Button("30分") { state.setPrivacyPause(minutes: 30) }
                        .buttonStyle(.bordered).controlSize(.mini)
                    Button("1小时") { state.setPrivacyPause(minutes: 60) }
                        .buttonStyle(.bordered).controlSize(.mini)
                }
            }

            Text(state.statusNote)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
                .lineLimit(2)

            Divider()

            HStack {
                Toggle("开机自启", isOn: Binding(
                    get: { state.launchAtLogin },
                    set: { state.toggleLaunchAtLogin($0) }
                ))
                .toggleStyle(.checkbox)
                .controlSize(.small)
                Spacer()
                Button("浏览器打开") {
                    state.openInDefaultBrowser()
                }
                .buttonStyle(.link)
                .font(.system(size: 11.5))
                Button("退出") {
                    state.shutdown()
                    NSApp.terminate(nil)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
        .padding(14)
        .frame(width: 348)
        .onAppear {
            state.periodicRefresh()
        }
    }
}

private struct StatBadge: View {
    let label: String
    let value: Int
    let accent: Color

    var body: some View {
        VStack(spacing: 2) {
            Text(compact(value))
                .font(.system(size: 13, weight: .semibold, design: .rounded))
                .foregroundStyle(accent)
            Text(label)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 6)
        .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 7))
    }

    private func compact(_ n: Int) -> String {
        if n >= 10_000 {
            return String(format: "%.1fw", Double(n) / 10_000.0)
        }
        return n.formatted()
    }
}

private struct PermissionPill: View {
    let title: String
    let granted: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Image(systemName: granted ? "checkmark.circle.fill" : "exclamationmark.circle.fill")
                    .font(.system(size: 10))
                    .foregroundStyle(granted ? .green : .orange)
                Text(title)
                    .font(.system(size: 11))
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 4)
        }
        .buttonStyle(.bordered)
        .controlSize(.mini)
    }
}

struct PermissionsWindowView: View {
    @ObservedObject var state: AppState

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text("Raw Memory · macOS 原生权限向导")
                        .font(.system(size: 17, weight: .semibold))
                    Text(state.isAppOwnedEngine ? "应用托管模式" : "独立服务模式")
                        .font(.system(size: 10.5, weight: .medium))
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background((state.isAppOwnedEngine ? Color.green : Color.secondary).opacity(0.14), in: Capsule())
                        .foregroundStyle(state.isAppOwnedEngine ? .green : .secondary)
                }
                Text("本地工作台与采集器均作为 Raw Memory.app 子进程运行，系统权限授权统一归属 Raw Memory（零 python 弹窗）。")
                    .font(.system(size: 12.5))
                    .foregroundStyle(.secondary)
            }

            VStack(spacing: 10) {
                PermissionCard(
                    icon: "calendar",
                    title: "日历（Calendar · 只读）",
                    subtitle: "通过原生 EventKit 只读同步近期与未来日程至本地 calendar.local（绝不修改日程、零 osascript 超时）。",
                    granted: state.permissions.calendar,
                    buttonTitle: state.permissions.calendarState == "not_determined" ? "立即授权" : "打开设置"
                ) {
                    state.requestOrOpenCalendarPermission()
                }

                PermissionCard(
                    icon: "checklist",
                    title: "提醒事项（Reminders · 只读）",
                    subtitle: "通过原生 EventKit 只读归档未完成待办提醒至本地上下文。",
                    granted: state.permissions.reminders,
                    buttonTitle: state.permissions.remindersState == "not_determined" ? "立即授权" : "打开设置"
                ) {
                    state.requestOrOpenRemindersPermission()
                }

                PermissionCard(
                    icon: "macwindow",
                    title: "辅助功能（Accessibility · 可选）",
                    subtitle: "用于精准识别前台窗口标题（Focus for Agent 停留时长统计，自动过滤密码管理器与无痕窗口）。",
                    granted: state.permissions.accessibility,
                    buttonTitle: "前往授权"
                ) {
                    PermissionsManager.requestAccessibility()
                }

                PermissionCard(
                    icon: "externaldrive.badge.checkmark",
                    title: "完全磁盘访问（Full Disk Access · 可选）",
                    subtitle: "解锁 Safari 浏览历史只读同步及本地导出目录扫描。",
                    granted: state.permissions.fullDiskAccess,
                    buttonTitle: "打开设置"
                ) {
                    PermissionsManager.openFullDiskAccessSettings()
                }
            }

            HStack {
                Text("Bundle ID: app.rawmemory.desktop")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                Spacer()
                Button("重新检测权限") {
                    state.refreshPermissions()
                }
                .buttonStyle(.borderedProminent)
            }
        }
        .padding(20)
        .frame(width: 540)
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
    let action: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 20))
                .foregroundStyle(granted ? .green : .orange)
                .frame(width: 34, height: 34)
                .background((granted ? Color.green : Color.orange).opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(title)
                        .font(.system(size: 13, weight: .semibold))
                    Text(granted ? "已授权" : "待开启")
                        .font(.system(size: 10.5, weight: .medium))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background((granted ? Color.green : Color.orange).opacity(0.16), in: Capsule())
                        .foregroundStyle(granted ? .green : .orange)
                }
                Text(subtitle)
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer()
            Button(granted ? "已就绪" : buttonTitle, action: action)
                .buttonStyle(.bordered)
                .controlSize(.small)
        }
        .padding(12)
        .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 10))
    }
}
