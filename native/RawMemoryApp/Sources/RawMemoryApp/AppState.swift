import AppKit
import Foundation
import ServiceManagement
import SwiftUI

@MainActor
final class AppState: ObservableObject {
    @Published var engineOnline: Bool = false
    @Published var engineHostMode: String = "unknown"
    @Published var permissions: PermissionStatus = PermissionStatus()
    @Published var counts: ChannelCountsSummary = ChannelCountsSummary()
    @Published var launchAtLogin: Bool = false
    @Published var pausedUntil: Date? = nil
    @Published var statusNote: String = "正在连接本地 Raw Memory 引擎…"
    @Published var sessionCapturedCount: Int = 0
    @Published var isSyncing: Bool = false

    let engine: EngineManager
    let calendarSensor: NativeCalendarSensor
    private var focusSensor: NativeFocusSensor?
    private var refreshTimer: Timer?
    private var didBootstrap: Bool = false
    private var consecutiveHealthFailures: Int = 0

    init() {
        let eng = EngineManager()
        self.engine = eng
        self.calendarSensor = NativeCalendarSensor(engine: eng)
    }

    var isPrivacyPaused: Bool {
        if let until = pausedUntil {
            return until > Date()
        }
        return false
    }

    var isAppOwnedEngine: Bool {
        engineHostMode == "app-owned" || engine.isAppOwned
    }

    var menuBarSubtitle: String {
        if isPrivacyPaused {
            let mins = max(1, Int(ceil((pausedUntil?.timeIntervalSinceNow ?? 0) / 60.0)))
            return "隐私暂停中（剩余 \(mins) 分钟）"
        }
        if !engineOnline {
            return "本地引擎未就绪"
        }
        let modeTag = isAppOwnedEngine ? "应用托管" : "外部服务"
        return "已入库 \(counts.total.formatted()) 条 · \(modeTag)"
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
            let ok = await engine.ensureRunning(preferAppOwned: true)
            self.engineOnline = ok
            self.engineHostMode = engine.hostMode
            if ok {
                self.statusNote = engine.isAppOwned
                    ? "Raw Memory 应用托管引擎在线 · 127.0.0.1:\(engine.port)"
                    : "本地引擎在线 · 127.0.0.1:\(engine.port)"
                if let c = await engine.fetchChannelCounts() {
                    self.counts = c
                }
                // Silent background calendar sync only if the user already granted EventKit access
                if self.permissions.calendar || self.permissions.reminders {
                    _ = await self.syncNativeCalendar(
                        daysBack: 30,
                        daysAhead: 14,
                        includeReminders: self.permissions.reminders,
                        promptIfNeeded: false
                    )
                }
            } else {
                self.statusNote = "未找到本地 runtime，请先执行 raw-collectors service install"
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
            let health = await engine.fetchHealth()
            if health.ok {
                self.consecutiveHealthFailures = 0
                self.engineHostMode = health.hostMode
                if !self.engineOnline {
                    self.engineOnline = true
                    self.statusNote = self.isAppOwnedEngine
                        ? "Raw Memory 应用托管引擎在线 · 127.0.0.1:\(engine.port)"
                        : "本地引擎在线 · 127.0.0.1:\(engine.port)"
                }
                if let c = await engine.fetchChannelCounts() {
                    self.counts = c
                }
            } else {
                self.consecutiveHealthFailures += 1
                // Tolerate brief sleep/wake or collector bursts without tearing down the UI;
                // auto-recover owned engine on the 3rd strike.
                if self.consecutiveHealthFailures == 3 {
                    let recovered = await engine.ensureRunning(preferAppOwned: true)
                    if recovered {
                        self.consecutiveHealthFailures = 0
                        self.engineOnline = true
                        self.engineHostMode = engine.hostMode
                        self.statusNote = "已自动恢复本地引擎 · 127.0.0.1:\(engine.port)"
                        if let c = await engine.fetchChannelCounts() {
                            self.counts = c
                        }
                        return
                    }
                }
                if self.consecutiveHealthFailures >= 3 {
                    self.engineOnline = false
                    self.engineHostMode = "offline"
                    self.statusNote = "本地引擎暂时不可达，正在等待恢复…"
                }
            }
        }
    }

    func syncNativeCalendar(
        daysBack: Int = 30,
        daysAhead: Int = 14,
        includeReminders: Bool = true,
        promptIfNeeded: Bool = true
    ) async -> CalendarSyncResult {
        let res = await calendarSensor.syncNow(
            daysBack: daysBack,
            daysAhead: daysAhead,
            includeReminders: includeReminders,
            promptIfNeeded: promptIfNeeded
        )
        refreshPermissions()
        if res.created > 0 {
            sessionCapturedCount += res.created
        }
        if res.ok {
            if let c = await engine.fetchChannelCounts() {
                self.counts = c
            }
        }
        if promptIfNeeded || res.created > 0 {
            self.statusNote = res.note
        }
        return res
    }

    func requestOrOpenCalendarPermission() {
        refreshPermissions()
        if permissions.calendarState == "not_determined" {
            Task {
                _ = await syncNativeCalendar(includeReminders: false, promptIfNeeded: true)
            }
        } else {
            PermissionsManager.openCalendarsSettings()
        }
    }

    func requestOrOpenRemindersPermission() {
        refreshPermissions()
        if permissions.remindersState == "not_determined" {
            Task {
                _ = await calendarSensor.requestRemindersAccess(promptIfNeeded: true)
                refreshPermissions()
                if permissions.reminders {
                    _ = await syncNativeCalendar(includeReminders: true, promptIfNeeded: false)
                }
            }
        } else {
            PermissionsManager.openRemindersSettings()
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
        statusNote = "正在同步浏览器、剪贴板、窗口与已授权原生来源…"
        Task {
            defer { self.isSyncing = false }
            _ = await engine.triggerCollectorSync("browser")
            _ = await engine.triggerCollectorSync("clipcontext")
            if self.permissions.calendar || self.permissions.reminders {
                _ = await self.syncNativeCalendar(
                    daysBack: 30,
                    daysAhead: 14,
                    includeReminders: self.permissions.reminders,
                    promptIfNeeded: false
                )
            }
            if let c = await engine.fetchChannelCounts() {
                self.counts = c
            }
            self.statusNote = "同步完成 · 共 \(self.counts.total.formatted()) 条本机记录"
        }
    }

    func openInDefaultBrowser() {
        NSWorkspace.shared.open(engine.baseURL)
    }

    func nativeStatusPayload() -> [String: Any] {
        refreshPermissions()
        return [
            "ok": true,
            "nativeHost": true,
            "engineOnline": engineOnline,
            "engineHostMode": engineHostMode,
            "isAppOwned": isAppOwnedEngine,
            "permissions": [
                "accessibility": permissions.accessibility,
                "fullDiskAccess": permissions.fullDiskAccess,
                "calendar": permissions.calendar,
                "reminders": permissions.reminders,
                "calendarState": permissions.calendarState,
                "remindersState": permissions.remindersState,
            ],
        ]
    }
}
