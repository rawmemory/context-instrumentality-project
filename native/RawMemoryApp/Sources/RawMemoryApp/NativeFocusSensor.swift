import AppKit
import ApplicationServices
import Foundation

/// 0ms Event-Driven Focus for Agent sensor powered by `NSWorkspace.didActivateApplicationNotification`.
final class NativeFocusSensor {
    private let engine: EngineManager
    private let isPaused: () -> Bool
    private let onEventsIngested: (Int) -> Void

    private var observer: NSObjectProtocol?
    private var sliceTimer: Timer?
    private var activeAppName: String = ""
    private var activeBundleID: String = ""
    private var activeWindowTitle: String = ""
    private var sessionStartMs: Int64 = 0

    private static let blockedAppTokens = [
        "1password", "bitwarden", "keychain", "keepass", "passwords",
        "loginwindow", "screensaver", "securityagent", "authagent",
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
    }

    func start() {
        stop()
        if let front = NSWorkspace.shared.frontmostApplication {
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
        // Flush long continuous focus slices every 5 minutes without requiring an app switch
        sliceTimer = Timer.scheduledTimer(withTimeInterval: 300.0, repeats: true) { [weak self] _ in
            self?.flushCurrentSession(keepOpen: true)
        }
    }

    func stop() {
        if let obs = observer {
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
            observer = nil
        }
        sliceTimer?.invalidate()
        sliceTimer = nil
        flushCurrentSession(keepOpen: false)
    }

    private func handleActivation(_ app: NSRunningApplication) {
        flushCurrentSession(keepOpen: false)

        let name = app.localizedName ?? ""
        let bundle = app.bundleIdentifier ?? ""

        activeAppName = name
        activeBundleID = bundle
        activeWindowTitle = frontWindowTitle(pid: app.processIdentifier)
        sessionStartMs = Int64(Date().timeIntervalSince1970 * 1000.0)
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

    private func flushCurrentSession(keepOpen: Bool) {
        guard !isPaused(), !activeAppName.isEmpty, sessionStartMs > 0 else { return }
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
        let dwellMs = nowMs - sessionStartMs
        guard dwellMs >= 10_000 else { return } // Ignore <10s rapid Cmd-Tab flickers

        let appLow = "\(activeAppName) \(activeBundleID)".lowercased()
        let titleLow = activeWindowTitle.lowercased()
        if Self.blockedAppTokens.contains(where: { appLow.contains($0) })
            || Self.blockedTitleTokens.contains(where: { titleLow.contains($0) })
        {
            if keepOpen { sessionStartMs = nowMs }
            return
        }

        let isLocalOnly = Self.localOnlyApps.contains(where: { appLow.contains($0) })
        let dwellSec = (Double(dwellMs) / 1000.0 * 10.0).rounded() / 10.0
        let title = activeWindowTitle.isEmpty ? activeAppName : "\(activeAppName): \(activeWindowTitle)"
        let sourceID = EngineManager.sha256Prefix("macos_app:\(activeAppName):\(activeWindowTitle):\(sessionStartMs)", length: 24)
        let attention = min(1.0, ((0.3 + min(Double(dwellMs), 600_000.0) / 800_000.0) * 1000.0).rounded() / 1000.0)

        let event: [String: Any] = [
            "source": "window",
            "kind": "window_focus",
            "t_start": sessionStartMs,
            "t_end": nowMs,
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

        if keepOpen {
            sessionStartMs = nowMs
        } else {
            sessionStartMs = 0
        }

        Task { [engine, onEventsIngested] in
            let created = await engine.ingestBatch([event])
            if created > 0 {
                await MainActor.run { onEventsIngested(created) }
            }
        }
    }
}
