import AppKit
import Foundation
import ServiceManagement
import SwiftUI

@MainActor
final class AppState: ObservableObject {
    @Published var engineOnline: Bool = false
    @Published var permissions: PermissionStatus = PermissionStatus()
    @Published var counts: ChannelCountsSummary = ChannelCountsSummary()
    @Published var launchAtLogin: Bool = false
    @Published var pausedUntil: Date? = nil
    @Published var statusNote: String = "正在连接本地 Raw Memory 引擎…"
    @Published var sessionCapturedCount: Int = 0
    @Published var isSyncing: Bool = false

    let engine = EngineManager()
    private var focusSensor: NativeFocusSensor?
    private var refreshTimer: Timer?
    private var didBootstrap: Bool = false
    private var consecutiveHealthFailures: Int = 0

    var isPrivacyPaused: Bool {
        if let until = pausedUntil {
            return until > Date()
        }
        return false
    }

    var menuBarSubtitle: String {
        if isPrivacyPaused {
            let mins = max(1, Int(ceil((pausedUntil?.timeIntervalSinceNow ?? 0) / 60.0)))
            return "隐私暂停中（剩余 \(mins) 分钟）"
        }
        if !engineOnline {
            return "本地引擎未就绪"
        }
        return "已入库 \(counts.total.formatted()) 条 · 全本地存储"
    }

    func bootstrap() {
        guard !didBootstrap else { return }
        didBootstrap = true
        refreshPermissions()
        refreshLoginState()

        let focus = NativeFocusSensor(
            engine: engine,
            isPaused: { [weak self] in self?.isPrivacyPaused ?? false },
            onEventsIngested: { [weak self] created in
                self?.sessionCapturedCount += created
            }
        )
        self.focusSensor = focus
        focus.start()

        Task {
            let ok = await engine.ensureRunning()
            self.engineOnline = ok
            self.statusNote = ok ? "本地引擎在线 · 127.0.0.1:\(engine.port)" : "未找到本地 runtime，请先执行 raw-collectors service install"
            if ok {
                if let c = await engine.fetchChannelCounts() {
                    self.counts = c
                }
            }
        }

        refreshTimer?.invalidate()
        refreshTimer = Timer.scheduledTimer(withTimeInterval: 15.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.periodicRefresh()
            }
        }
    }

    func shutdown() {
        refreshTimer?.invalidate()
        focusSensor?.stop()
        engine.stopOwnedProcesses()
    }

    func periodicRefresh() {
        if let until = pausedUntil, until <= Date() {
            pausedUntil = nil
            statusNote = "隐私暂停已结束，恢复本地采集"
        }
        refreshPermissions()
        refreshLoginState()
        refreshCountsAsync()
    }

    func refreshPermissions() {
        permissions = PermissionsManager.checkAll()
    }

    func refreshLoginState() {
        launchAtLogin = SMAppService.mainApp.status == .enabled
    }

    func refreshCountsAsync() {
        Task {
            let ok = await engine.checkHealth()
            if ok {
                self.consecutiveHealthFailures = 0
                if !self.engineOnline {
                    self.engineOnline = true
                    self.statusNote = "本地引擎在线 · 127.0.0.1:\(engine.port)"
                }
                if let c = await engine.fetchChannelCounts() {
                    self.counts = c
                }
            } else {
                self.consecutiveHealthFailures += 1
                // Tolerate brief sleep/wake or collector bursts without tearing down the UI
                if self.consecutiveHealthFailures >= 3 {
                    self.engineOnline = false
                    self.statusNote = "本地引擎暂时不可达，正在等待恢复…"
                }
            }
        }
    }

    func setPrivacyPause(minutes: Int?) {
        if let m = minutes, m > 0 {
            pausedUntil = Date().addingTimeInterval(TimeInterval(m * 60))
            statusNote = "已暂停采集 \(m) 分钟"
        } else {
            pausedUntil = nil
            statusNote = "已恢复本地采集"
        }
    }

    func toggleLaunchAtLogin(_ enabled: Bool) {
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
            launchAtLogin = SMAppService.mainApp.status == .enabled
            statusNote = launchAtLogin ? "已开启登录时自动启动" : "已关闭登录时自动启动"
        } catch {
            launchAtLogin = SMAppService.mainApp.status == .enabled
            statusNote = "开机自启需将 Raw Memory.app 放入 /Applications"
        }
    }

    func syncAllChannelsNow() {
        guard !isSyncing else { return }
        isSyncing = true
        statusNote = "正在同步浏览器、剪贴板与窗口上下文…"
        Task {
            defer { self.isSyncing = false }
            _ = await engine.triggerCollectorSync("browser")
            _ = await engine.triggerCollectorSync("clipcontext")
            if let c = await engine.fetchChannelCounts() {
                self.counts = c
            }
            self.statusNote = "同步完成 · 共 \(self.counts.total.formatted()) 条本机记录"
        }
    }

    func openInDefaultBrowser() {
        NSWorkspace.shared.open(engine.baseURL)
    }
}
