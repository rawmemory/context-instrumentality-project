import AppKit
import ApplicationServices
import CoreGraphics
import Foundation

/// 0ms Event-Driven Focus for Agent sensor powered by `NSWorkspace.didActivateApplicationNotification`.
/// Includes HID idle-aware AFK truncation, display/system sleep gating, macOS system overlay daemon
/// filtering, privacy-pause segment truncation, and a disk-backed offline spool queue so transient
/// backend disconnects or app shutdown never drop valid focus intervals.
final class NativeFocusSensor {
    private let engine: EngineManager
    private let isPaused: () -> Bool
    private let onEventsIngested: (Int) -> Void

    private var observer: NSObjectProtocol?
    private var heartbeatTimer: Timer?
    private var isSystemSleeping: Bool = false
    private var activeAppName: String = ""
    private var activeBundleID: String = ""
    private var activeWindowTitle: String = ""
    private var sessionStartMs: Int64 = 0
    private var pendingQueue: [[String: Any]] = []
    private var isDrainingQueue: Bool = false

    private var spoolFileURL: URL {
        engine.dataDir.appendingPathComponent("logs/focus_pending_queue.json")
    }

    private static let heartbeatIntervalSec: TimeInterval = 30.0
    private static let idleThresholdSec: TimeInterval = 180.0
    private static let maxSliceDurationMs: Int64 = 300_000
    private static let maxUnbrokenSliceMs: Int64 = 900_000

    private static let blockedAppTokens = [
        "1password", "bitwarden", "keychain", "keepass", "passwords",
        "loginwindow", "screensaver", "securityagent", "authagent",
        "usernotificationcenter", "notificationcenter", "controlcenter",
        "coreservicesuiagent", "coreautha", "localauthentication.uiagent",
        "universalcontrol", "com.apple.dock", "com.apple.spotlight",
        "com.apple.windowmanager", "com.apple.systemuiserver",
    ]
    private static let blockedExactAppNames: Set<String> = [
        "dock", "spotlight", "windowmanager", "systemuiserver", "coreauthui",
    ]
    private static let blockedTitleTokens = [
        "incognito", "inprivate", "private browsing", "无痕", "隐私浏览", "password", "密码",
    ]
    private static let localOnlyApps = [
        "mail", "outlook", "messages", "chat", "messenger",
    ]

    init(
        engine: EngineManager,
        isPaused: @escaping () -> Bool,
        onEventsIngested: @escaping (Int) -> Void
    ) {
        self.engine = engine
        self.isPaused = isPaused
        self.onEventsIngested = onEventsIngested
        loadSpoolFromDisk()
    }

    private static func systemIdleSeconds() -> TimeInterval {
        guard let anyInput = CGEventType(rawValue: UInt32.max) else { return 0 }
        let idle = CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: anyInput)
        return (idle.isFinite && idle >= 0) ? idle : 0
    }

    private static func isBlockedWindow(appName: String, bundleID: String, windowTitle: String) -> Bool {
        let exactName = appName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if blockedExactAppNames.contains(exactName) {
            return true
        }
        let appLow = "\(appName) \(bundleID)".lowercased()
        if blockedAppTokens.contains(where: { appLow.contains($0) }) {
            return true
        }
        let titleLow = windowTitle.lowercased()
        return blockedTitleTokens.contains(where: { titleLow.contains($0) })
    }

    func start() {
        stop()
        if !isPaused(), !isSystemSleeping, Self.systemIdleSeconds() < Self.idleThresholdSec,
           let front = NSWorkspace.shared.frontmostApplication
        {
            handleActivation(front)
        }
        observer = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication else { return }
            self?.handleActivation(app)
        }
        // Poll HID idle state every 30s so AFK/overnight stretches stop cleanly at the last real input
        // while continuous active sessions still flush every 5 minutes without requiring an app switch.
        heartbeatTimer = Timer.scheduledTimer(withTimeInterval: Self.heartbeatIntervalSec, repeats: true) { [weak self] _ in
            self?.handleHeartbeatTick()
        }
        drainPendingQueueAsync()
    }

    /// Immediately truncate active tracking when entering privacy pause, and reset start time on resume
    /// so paused intervals are never folded into post-resume focus time.
    func onPrivacyPauseChanged(paused: Bool) {
        if paused {
            let idleSec = Self.systemIdleSeconds()
            let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
            let effectiveEndMs: Int64? = idleSec >= 5.0 ? (nowMs - Int64(idleSec * 1000.0)) : nil
            flushCurrentSession(keepOpen: false, allowWhilePaused: true, customEndMs: effectiveEndMs)
            sessionStartMs = 0
        } else {
            if !isSystemSleeping, Self.systemIdleSeconds() < Self.idleThresholdSec,
               let front = NSWorkspace.shared.frontmostApplication
            {
                activeAppName = front.localizedName ?? ""
                activeBundleID = front.bundleIdentifier ?? ""
                activeWindowTitle = frontWindowTitle(pid: front.processIdentifier)
                sessionStartMs = Int64(Date().timeIntervalSince1970 * 1000.0)
            } else {
                sessionStartMs = 0
            }
            drainPendingQueueAsync()
        }
    }

    /// Suspend focus recording across display/system sleep so overnight idle or dark-wake cycles
    /// never emit bogus focus slices.
    func onSystemSleepChanged(sleeping: Bool) {
        if sleeping {
            isSystemSleeping = true
            let idleSec = Self.systemIdleSeconds()
            let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
            let effectiveEndMs: Int64? = idleSec >= 5.0 ? (nowMs - Int64(idleSec * 1000.0)) : nil
            flushCurrentSession(keepOpen: false, allowWhilePaused: true, customEndMs: effectiveEndMs)
            sessionStartMs = 0
        } else {
            isSystemSleeping = false
            if !isPaused(), Self.systemIdleSeconds() < Self.idleThresholdSec,
               let front = NSWorkspace.shared.frontmostApplication
            {
                activeAppName = front.localizedName ?? ""
                activeBundleID = front.bundleIdentifier ?? ""
                activeWindowTitle = frontWindowTitle(pid: front.processIdentifier)
                sessionStartMs = Int64(Date().timeIntervalSince1970 * 1000.0)
            } else {
                // Dark wake / Power Nap while still idle: keep closed until real input returns.
                sessionStartMs = 0
            }
            drainPendingQueueAsync()
        }
    }

    func stop() {
        if let obs = observer {
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
            observer = nil
        }
        heartbeatTimer?.invalidate()
        heartbeatTimer = nil
        let idleSec = Self.systemIdleSeconds()
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
        let effectiveEndMs: Int64? = idleSec >= 5.0 ? (nowMs - Int64(idleSec * 1000.0)) : nil
        if let evt = buildCurrentSessionEvent(keepOpen: false, allowWhilePaused: false, customEndMs: effectiveEndMs) {
            enqueueEvent(evt)
        }
        saveSpoolToDisk()
    }

    private func handleHeartbeatTick() {
        if isPaused() || isSystemSleeping {
            sessionStartMs = 0
            return
        }
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
        let idleSec = Self.systemIdleSeconds()
        if idleSec >= Self.idleThresholdSec {
            if sessionStartMs > 0 {
                let effectiveEndMs = nowMs - Int64(idleSec * 1000.0)
                flushCurrentSession(keepOpen: false, customEndMs: effectiveEndMs)
                sessionStartMs = 0
            }
            return
        }
        if sessionStartMs == 0 {
            if let front = NSWorkspace.shared.frontmostApplication {
                activeAppName = front.localizedName ?? ""
                activeBundleID = front.bundleIdentifier ?? ""
                activeWindowTitle = frontWindowTitle(pid: front.processIdentifier)
                sessionStartMs = nowMs - Int64(min(idleSec, Self.heartbeatIntervalSec) * 1000.0)
            }
            drainPendingQueueAsync()
            return
        }
        if nowMs - sessionStartMs >= Self.maxSliceDurationMs {
            flushCurrentSession(keepOpen: true)
        }
    }

    private func handleActivation(_ app: NSRunningApplication) {
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
        let idleSec = Self.systemIdleSeconds()
        let effectiveEndMs: Int64? = idleSec >= 5.0 ? (nowMs - Int64(idleSec * 1000.0)) : nil
        flushCurrentSession(keepOpen: false, customEndMs: effectiveEndMs)

        if isPaused() || isSystemSleeping || idleSec >= Self.idleThresholdSec {
            sessionStartMs = 0
            return
        }

        let name = app.localizedName ?? ""
        let bundle = app.bundleIdentifier ?? ""

        activeAppName = name
        activeBundleID = bundle
        activeWindowTitle = frontWindowTitle(pid: app.processIdentifier)
        sessionStartMs = nowMs
    }

    private func frontWindowTitle(pid: pid_t) -> String {
        guard AXIsProcessTrusted(), pid > 0 else { return "" }
        let appElem = AXUIElementCreateApplication(pid)
        var winRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(appElem, kAXFocusedWindowAttribute as CFString, &winRef) == .success,
              let win = winRef
        else { return "" }
        var titleRef: CFTypeRef?
        // swiftlint:disable:next force_cast
        let axWin = win as! AXUIElement
        guard AXUIElementCopyAttributeValue(axWin, kAXTitleAttribute as CFString, &titleRef) == .success else { return "" }
        return (titleRef as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    private func buildCurrentSessionEvent(
        keepOpen: Bool,
        allowWhilePaused: Bool,
        customEndMs: Int64? = nil
    ) -> [String: Any]? {
        if !allowWhilePaused && (isPaused() || isSystemSleeping) {
            sessionStartMs = 0
            return nil
        }
        guard !activeAppName.isEmpty, sessionStartMs > 0 else { return nil }
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
        let endMs = customEndMs ?? nowMs
        let dwellMs = endMs - sessionStartMs
        guard dwellMs >= 10_000, dwellMs <= Self.maxUnbrokenSliceMs else {
            if !keepOpen || dwellMs > Self.maxUnbrokenSliceMs {
                sessionStartMs = 0
            }
            return nil
        }

        if Self.isBlockedWindow(appName: activeAppName, bundleID: activeBundleID, windowTitle: activeWindowTitle) {
            sessionStartMs = keepOpen ? endMs : 0
            return nil
        }

        let appLow = "\(activeAppName) \(activeBundleID)".lowercased()
        let isLocalOnly = Self.localOnlyApps.contains(where: { appLow.contains($0) })
        let dwellSec = (Double(dwellMs) / 1000.0 * 10.0).rounded() / 10.0
        let title = activeWindowTitle.isEmpty ? activeAppName : "\(activeAppName): \(activeWindowTitle)"
        let sourceID = EngineManager.sha256Prefix("macos_app:\(activeAppName):\(activeWindowTitle):\(sessionStartMs)", length: 24)
        let attention = min(1.0, ((0.3 + min(Double(dwellMs), 600_000.0) / 800_000.0) * 1000.0).rounded() / 1000.0)

        let event: [String: Any] = [
            "source": "window",
            "kind": "window_focus",
            "t_start": sessionStartMs,
            "t_end": endMs,
            "actor": "self",
            "device_id": EngineManager.defaultDeviceID(),
            "attention": attention,
            "content": [
                "title": String(title.prefix(240)),
                "text": "[\(activeAppName)] \(activeWindowTitle) (focus \(dwellSec)s)".trimmingCharacters(in: .whitespaces),
                "summary": "Focused \(activeAppName) for \(dwellSec)s",
            ],
            "context": [
                "app_name": activeAppName,
                "app_bundle": activeBundleID,
                "window_title": String(activeWindowTitle.prefix(240)),
                "dwell_ms": dwellMs,
                "capture_backend": "macos_app_workspace",
            ],
            "provenance": [
                "connector": "focus-for-agent/macos-app",
                "source_id": sourceID,
                "locator": "window://\(activeBundleID.isEmpty ? activeAppName : activeBundleID)#\(sessionStartMs)",
            ],
            "privacy": [
                "tier": isLocalOnly ? "local_only" : "shareable",
                "pii_tags": isLocalOnly ? ["sensitive_app"] : [],
            ],
        ]

        sessionStartMs = keepOpen ? endMs : 0
        return event
    }

    private func flushCurrentSession(keepOpen: Bool, allowWhilePaused: Bool = false, customEndMs: Int64? = nil) {
        if let evt = buildCurrentSessionEvent(
            keepOpen: keepOpen,
            allowWhilePaused: allowWhilePaused,
            customEndMs: customEndMs
        ) {
            enqueueEvent(evt)
            saveSpoolToDisk()
            drainPendingQueueAsync()
        } else if !isPaused() && !pendingQueue.isEmpty {
            drainPendingQueueAsync()
        }
    }

    private func enqueueEvent(_ evt: [String: Any]) {
        pendingQueue.append(evt)
        if pendingQueue.count > 200 {
            pendingQueue.removeFirst(pendingQueue.count - 200)
        }
    }

    private func drainPendingQueueAsync() {
        guard !isDrainingQueue, !pendingQueue.isEmpty else { return }
        isDrainingQueue = true
        let batch = pendingQueue
        let batchCount = batch.count
        let eng = engine
        let onIngested = onEventsIngested
        Task { [weak self] in
            let stats = await eng.ingestBatchWithStats(batch, chunkSize: 50)
            await self?.finishDrain(batchCount: batchCount, stats: stats, onIngested: onIngested)
        }
    }

    @MainActor
    private func finishDrain(
        batchCount: Int,
        stats: BatchIngestStats,
        onIngested: @escaping @MainActor (Int) -> Void
    ) {
        isDrainingQueue = false
        if stats.ok {
            if pendingQueue.count >= batchCount {
                pendingQueue.removeFirst(batchCount)
            } else {
                pendingQueue.removeAll()
            }
            saveSpoolToDisk()
            if stats.created > 0 {
                onIngested(stats.created)
            }
        }
    }

    private func loadSpoolFromDisk() {
        guard FileManager.default.fileExists(atPath: spoolFileURL.path),
              let data = try? Data(contentsOf: spoolFileURL),
              let arr = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]]
        else { return }
        pendingQueue = Array(arr.suffix(200))
    }

    private func saveSpoolToDisk() {
        let dir = spoolFileURL.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        if pendingQueue.isEmpty {
            try? FileManager.default.removeItem(at: spoolFileURL)
            return
        }
        guard let data = try? JSONSerialization.data(withJSONObject: pendingQueue) else { return }
        try? data.write(to: spoolFileURL, options: .atomic)
    }
}
