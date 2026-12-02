import AppKit
import ApplicationServices
import CoreGraphics
import EventKit
import Foundation
import Security

enum SigningStatus: Equatable {
    case teamSigned
    case adHoc
    case unknown
}

struct PermissionStatus: Equatable {
    var screenRecording: Bool = false
    var accessibility: Bool = false
    var fullDiskAccess: Bool = false
    var calendar: Bool = false
    var reminders: Bool = false
    var calendarState: String = "not_determined"
    var remindersState: String = "not_determined"
}

enum PermissionsManager {
    static let screenCaptureURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!
    static let accessibilityURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")!
    static let fullDiskAccessURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")!
    static let calendarsURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars")!
    static let remindersURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Reminders")!

    static func checkAll() -> PermissionStatus {
        let screenOK = CGPreflightScreenCaptureAccess()
        let axOK = AXIsProcessTrusted()
        let fdaOK = checkFullDiskAccess()
        let calStatus = EKEventStore.authorizationStatus(for: .event)
        let remStatus = EKEventStore.authorizationStatus(for: .reminder)
        return PermissionStatus(
            screenRecording: screenOK,
            accessibility: axOK,
            fullDiskAccess: fdaOK,
            calendar: isAuthorized(calStatus),
            reminders: isAuthorized(remStatus),
            calendarState: authStateLabel(calStatus),
            remindersState: authStateLabel(remStatus)
        )
    }

    static func isAuthorized(_ status: EKAuthorizationStatus) -> Bool {
        status == .fullAccess
    }

    static func authStateLabel(_ status: EKAuthorizationStatus) -> String {
        switch status {
        case .fullAccess: return "authorized"
        case .writeOnly: return "write_only"
        case .denied: return "denied"
        case .restricted: return "restricted"
        case .notDetermined: return "not_determined"
        @unknown default: return "unknown"
        }
    }

    /// Non-invasive read-only probe of TCC-protected user databases.
    static func checkFullDiskAccess() -> Bool {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let probes = [
            "\(home)/Library/Application Support/com.apple.TCC/TCC.db",
            "\(home)/Library/Safari/History.db",
            "\(home)/Library/Safari/Bookmarks.plist",
            "\(home)/Library/Group Containers/group.com.apple.usernoted/db2/db",
        ]
        for path in probes {
            if let fh = FileHandle(forReadingAtPath: path) {
                try? fh.close()
                return true
            }
        }
        return false
    }

    /// Inspects the running app bundle's code signature to distinguish Team-backed certificate
    /// signing, ad-hoc signing, and unreadable/unknown signature state.
    static func signingStatus() -> SigningStatus {
        var code: SecCode?
        guard SecCodeCopySelf([], &code) == errSecSuccess, let selfCode = code else {
            return .unknown
        }
        var staticCode: SecStaticCode?
        guard SecCodeCopyStaticCode(selfCode, [], &staticCode) == errSecSuccess, let sCode = staticCode else {
            return .unknown
        }
        var infoCF: CFDictionary?
        let flags = SecCSFlags(rawValue: kSecCSSigningInformation)
        guard SecCodeCopySigningInformation(sCode, flags, &infoCF) == errSecSuccess,
              let info = infoCF as? [String: Any]
        else {
            return .unknown
        }
        if let team = info[kSecCodeInfoTeamIdentifier as String] as? String, !team.isEmpty {
            return .teamSigned
        }
        if let rawFlags = info[kSecCodeInfoFlags as String] as? UInt32,
           (rawFlags & SecCodeSignatureFlags.adhoc.rawValue) != 0
        {
            return .adHoc
        }
        return .unknown
    }

    static func hasStableSigningIdentity() -> Bool {
        signingStatus() == .teamSigned
    }

    static func requestScreenRecording() {
        _ = CGRequestScreenCaptureAccess()
        NSWorkspace.shared.open(screenCaptureURL)
    }

    static func requestAccessibility() {
        let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(opts)
        NSWorkspace.shared.open(accessibilityURL)
    }

    static func openFullDiskAccessSettings() {
        NSWorkspace.shared.open(fullDiskAccessURL)
    }

    static func openCalendarsSettings() {
        NSWorkspace.shared.open(calendarsURL)
    }

    static func openRemindersSettings() {
        NSWorkspace.shared.open(remindersURL)
    }
}
