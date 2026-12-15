import AppKit
import Foundation
import LocalAuthentication
import os
import Security
import SwiftUI

struct VaultAttachmentSummary: Identifiable, Equatable, Sendable {
    var id: String { attachmentId }
    let attachmentId: String
    let recordId: String
    let recordTitle: String
    let slot: String
    let slotLabel: String
    let label: String
    let filename: String
    let mimeType: String
    let byteSize: Int

    var displaySlotTitle: String {
        if !slotLabel.isEmpty { return slotLabel }
        if !label.isEmpty { return label }
        switch slot {
        case "id_front": return "身份证人像面"
        case "id_back": return "身份证国徽面"
        case "id_handheld": return "手持身份证"
        case "license_original": return "营业执照正本"
        case "license_copy": return "营业执照副本"
        case "license_stamped": return "盖章复印件"
        case "passport_bio": return "护照资料页"
        default: return "证件/图片原件"
        }
    }

    var formattedByteSize: String {
        if byteSize <= 0 { return "" }
        if byteSize < 1024 { return "\(byteSize) B" }
        if byteSize < 1024 * 1024 {
            return "\(max(1, Int((Double(byteSize) / 1024.0).rounded()))) KB"
        }
        return String(format: "%.1f MB", Double(byteSize) / (1024.0 * 1024.0))
    }
}

struct VaultPendingRequest: Identifiable, Equatable, Sendable {
    let id: String
    let mode: String
    let agentName: String
    let subjectId: String
    let recordId: String
    let requestedFields: [String]
    let requestedFieldLabels: [String: String]
    let purpose: String
    let targetOrigin: String
    let command: [String]
    let copyTtlSeconds: Int
    let httpMethod: String
    let httpUrl: String
    let attachmentSummaries: [VaultAttachmentSummary]
    let deliveryMode: String
    let watermark: Bool
    let watermarkText: String
    let ttlSeconds: Int
    let createdAt: Int64
    let expiresAt: Int64

    var isBlindMode: Bool {
        mode == "blind_grant" || mode == "blind_exec" || mode == "blind_copy" || mode == "blind_http"
    }

    var isScopedFileMode: Bool {
        mode == "scoped_file"
    }

    var formattedAgentName: String {
        let raw = agentName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return "AI 助手" }
        switch raw.lowercased() {
        case "antigravity": return "Antigravity"
        case "codex": return "Codex"
        case "claude", "claude_desktop", "claude-desktop": return "Claude"
        case "claude_code", "claude-code": return "Claude Code"
        case "cursor": return "Cursor"
        case "windsurf": return "Windsurf"
        case "gemini", "gemini_cli", "gemini-cli": return "Gemini CLI"
        case "opencode": return "OpenCode"
        case "zed": return "Zed"
        case "agent": return "AI 助手"
        default: return raw
        }
    }

    static func humanizedFieldLabel(for key: String, labels: [String: String] = [:]) -> String {
        if let mapped = labels[key]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !mapped.isEmpty,
           mapped != key
        {
            return mapped
        }
        switch key.lowercased() {
        case "full_name": return "姓名"
        case "legal_name_en": return "英文法定名"
        case "holder_name": return "持有人姓名"
        case "birth_date": return "出生日期"
        case "role_relation": return "身份关系"
        case "phone", "phones": return "联系电话"
        case "email", "emails": return "电子邮箱"
        case "address", "addresses", "billing_address", "registered_address": return "地址"
        case "postal_code": return "邮政编码"
        case "doc_type": return "证件类型"
        case "doc_number": return "证件号码"
        case "issue_date": return "签发日期"
        case "expiry_date": return "有效期"
        case "expiry_month": return "有效期（月）"
        case "expiry_year": return "有效期（年）"
        case "issuing_authority": return "签发机关"
        case "company_name": return "公司名称"
        case "legal_representative": return "法定代表人"
        case "credit_code", "tax_id", "unified_social_credit_code": return "统一社会信用代码 / 税号"
        case "bank_name": return "开户银行"
        case "bank_account", "bank_accounts": return "银行账号"
        case "card_number": return "银行卡号"
        case "cardholder_name": return "持卡人姓名"
        case "cvv": return "安全码"
        case "username": return "账号"
        case "password": return "密码"
        case "totp_secret": return "动态验证码密钥"
        case "api_key", "token", "secret", "value": return "加密凭据"
        default:
            let words = key.split(whereSeparator: { $0 == "_" || $0 == "-" }).map { $0.capitalized }
            return words.isEmpty ? key : words.joined(separator: " ")
        }
    }

    func displayFieldLabel(for key: String) -> String {
        Self.humanizedFieldLabel(for: key, labels: requestedFieldLabels)
    }

    var modeBadgeTitle: String {
        switch mode {
        case "scoped_file": return "证件图片临时授权（到期自动擦除）"
        case "blind_grant": return "高敏凭据自动填表（明文不给 AI）"
        case "blind_exec": return "本地命令安全注入（输出自动脱敏）"
        case "blind_copy":
            return attachmentSummaries.isEmpty
                ? "安全剪贴板交付（防采集 · 自动清空）"
                : "证件图片安全剪贴板（防采集 · 自动清空）"
        case "blind_http":
            return attachmentSummaries.isEmpty
                ? "受控 API 代理请求（零密钥暴露）"
                : "受控证件上传代理（零原图暴露）"
        default: return "隐私字段单次确认"
        }
    }
}

struct VaultConcealedField: Identifiable, Sendable {
    var id: String { key }
    let key: String
    let label: String
    let value: String
}

enum VaultKeychainHelper {
    private static let service = "app.rawmemory.vault.master"
    private static let blindDelegateService = "app.rawmemory.vault.blind_delegate"

    static func accountKey(for dataDir: URL) -> String {
        EngineManager.sha256Prefix(dataDir.standardizedFileURL.path, length: 24)
    }

    private static func blindDelegateFlagKey(for account: String) -> String {
        "rawmemory.vault.blindDelegateEnabled.\(account)"
    }

    static func isBlindDelegateEnabled(account: String) -> Bool {
        UserDefaults.standard.bool(forKey: blindDelegateFlagKey(for: account))
            && hasBlindDelegatePassphrase(account: account)
    }

    static func setBlindDelegateEnabled(_ enabled: Bool, account: String) {
        UserDefaults.standard.set(enabled, forKey: blindDelegateFlagKey(for: account))
    }

    static func hasStoredPassphrase(account: String) -> Bool {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecMatchLimit as String: kSecMatchLimitOne,
            kSecReturnAttributes as String: true,
        ]
        var result: AnyObject?
        return SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess
    }

    static func hasBlindDelegatePassphrase(account: String) -> Bool {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: blindDelegateService,
            kSecAttrAccount as String: account,
            kSecMatchLimit as String: kSecMatchLimitOne,
            kSecReturnAttributes as String: true,
        ]
        var result: AnyObject?
        return SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess
    }

    @discardableResult
    static func savePassphrase(_ passphrase: String, account: String) -> Bool {
        guard let data = passphrase.data(using: .utf8), !data.isEmpty else { return false }
        deletePassphrase(account: account)
        let attrs: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecAttrSynchronizable as String: kCFBooleanFalse as Any,
            kSecValueData as String: data,
        ]
        return SecItemAdd(attrs as CFDictionary, nil) == errSecSuccess
    }

    static func deletePassphrase(account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
    }

    @discardableResult
    static func saveBlindDelegatePassphrase(_ passphrase: String, account: String) -> Bool {
        guard let data = passphrase.data(using: .utf8), !data.isEmpty else { return false }
        deleteBlindDelegatePassphrase(account: account)
        let attrs: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: blindDelegateService,
            kSecAttrAccount as String: account,
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecAttrSynchronizable as String: kCFBooleanFalse as Any,
            kSecValueData as String: data,
        ]
        let ok = SecItemAdd(attrs as CFDictionary, nil) == errSecSuccess
        if ok {
            setBlindDelegateEnabled(true, account: account)
        }
        return ok
    }

    static func deleteBlindDelegatePassphrase(account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: blindDelegateService,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
        setBlindDelegateEnabled(false, account: account)
    }

    /// Reads the owner-opted-in blind-delegate key silently on app launch.
    /// STRICT INVARIANT: This credential MUST ONLY be posted to `/api/vault/blind-delegate/arm`
    /// with `unlock_ui: false` (T3 non-plaintext blind use only) — NEVER to `/api/vault/unlock`.
    static func readBlindDelegatePassphraseSilently(account: String) -> String? {
        guard UserDefaults.standard.bool(forKey: blindDelegateFlagKey(for: account)) else { return nil }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: blindDelegateService,
            kSecAttrAccount as String: account,
            kSecMatchLimit as String: kSecMatchLimitOne,
            kSecReturnData as String: true,
        ]
        var item: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess,
              let data = item as? Data,
              let pw = String(data: data, encoding: .utf8),
              !pw.isEmpty
        else {
            return nil
        }
        return pw
    }

    static func retrieveWithBiometrics(account: String, reason: String) async -> (passphrase: String?, error: String?) {
        let ctx = LAContext()
        ctx.touchIDAuthenticationAllowableReuseDuration = 0
        var authErr: NSError?
        guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &authErr) else {
            return (nil, authErr?.localizedDescription ?? "本机未启用 Touch ID 或系统密码验证")
        }
        let evalResult: (Bool, String?) = await withCheckedContinuation { cont in
            ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { ok, err in
                if ok && err == nil {
                    cont.resume(returning: (true, nil))
                } else if let laErr = err as? LAError {
                    let msg: String
                    switch laErr.code {
                    case .userCancel, .appCancel, .systemCancel:
                        msg = "已取消生物识别验证"
                    case .biometryLockout:
                        msg = "Touch ID 已被系统锁定，请先输入设备密码解锁"
                    case .authenticationFailed:
                        msg = "Touch ID / 身份验证未通过"
                    default:
                        msg = laErr.localizedDescription
                    }
                    cont.resume(returning: (false, msg))
                } else {
                    cont.resume(returning: (false, err?.localizedDescription ?? "生物识别验证失败"))
                }
            }
        }
        guard evalResult.0 else {
            return (nil, evalResult.1 ?? "已取消生物识别验证")
        }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecMatchLimit as String: kSecMatchLimitOne,
            kSecReturnData as String: true,
        ]
        var item: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess,
              let data = item as? Data,
              let pw = String(data: data, encoding: .utf8),
              !pw.isEmpty
        else {
            return (nil, "未能从钥匙串读取主口令，请手动输入")
        }
        return (pw, nil)
    }
}

enum VaultConcealedClipboard {
    private static let concealedType = NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType")
    private static let transientType = NSPasteboard.PasteboardType("org.nspasteboard.TransientType")

    @MainActor
    static func copyConcealed(_ value: String, clearAfterSeconds: TimeInterval = 20.0) {
        let pb = NSPasteboard.general
        pb.clearContents()
        let item = NSPasteboardItem()
        item.setString(value, forType: .string)
        item.setData(Data(), forType: concealedType)
        item.setData(Data(), forType: transientType)
        pb.writeObjects([item])
        let stamp = pb.changeCount
        DispatchQueue.main.asyncAfter(deadline: .now() + clearAfterSeconds) {
            if NSPasteboard.general.changeCount == stamp {
                NSPasteboard.general.clearContents()
            }
        }
    }
}

@MainActor
final class VaultApprovalCoordinator: ObservableObject {
    @Published var pendingRequests: [VaultPendingRequest] = []
    @Published var vaultUnlocked: Bool = false
    @Published var blindDelegateArmed: Bool = false
    @Published var blindDelegateEnabledInKeychain: Bool = false
    @Published var isDeciding: Bool = false
    @Published var isUnlockingVault: Bool = false
    @Published var errorMessage: String = ""
    @Published var approvedGrantOrigin: String = ""
    @Published var approvedGrantFields: [VaultConcealedField] = []
    @Published var copiedFieldKey: String = ""
    @Published var hasKeychainPassphrase: Bool = false
    @Published private(set) var isWatching: Bool = false
    @Published private(set) var watcherStatus: String = "stopped"

    private static let logger = Logger(subsystem: "app.rawmemory.desktop", category: "VaultApprovalWatcher")
    private static let initialReconnectBackoffNs: UInt64 = 2_000_000_000
    private static let maxReconnectBackoffNs: UInt64 = 5_000_000_000

    private let engine: EngineManager
    private let longPollSession: URLSession
    private var watchTask: Task<Void, Never>?
    private var watchTaskToken: UUID?
    private var refreshPendingTask: Task<Void, Never>?
    private var lastSeq: Int = 0
    private var consecutivePollFailures: Int = 0
    private var seenPopupIds: Set<String> = []
    private var isSleeping: Bool = false
    private var userFullLocked: Bool = false
    private var serverDisarmedByOwner: Bool = false
    private var autoArmAuthRejected: Bool = false
    private var lastAutoArmAttemptAt: Date = .distantPast
    private var panel: NSPanel?
    private var previousFrontmostApp: NSRunningApplication?
    private var panelCloseDelegate: VaultApprovalPanelDelegate?
    private var pendingFocusRestoreWorkItem: DispatchWorkItem?

    var keychainAccount: String {
        VaultKeychainHelper.accountKey(for: engine.dataDir)
    }

    init(engine: EngineManager) {
        self.engine = engine
        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:]
        cfg.timeoutIntervalForRequest = 36.0
        cfg.timeoutIntervalForResource = 40.0
        self.longPollSession = URLSession(configuration: cfg)
        let acct = VaultKeychainHelper.accountKey(for: engine.dataDir)
        self.hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: acct)
        self.blindDelegateEnabledInKeychain = VaultKeychainHelper.isBlindDelegateEnabled(account: acct)
    }

    private func updateWatcherState(status: String, watching: Bool, reason: String) {
        let prevStatus = watcherStatus
        let prevWatching = isWatching
        watcherStatus = status
        isWatching = watching
        if prevStatus != status || prevWatching != watching {
            Self.logger.info(
                "Vault approval watcher transition: \(prevStatus, privacy: .public) -> \(status, privacy: .public) (watching=\(watching, privacy: .public), reason=\(reason, privacy: .public))"
            )
            engine.appendDiagnosticLog(
                "vault_watcher.log",
                tag: "VaultApprovalWatcher",
                message: "state \(prevStatus) -> \(status) (watching=\(watching), reason=\(reason))"
            )
        }
    }

    func start() {
        guard !isSleeping else {
            updateWatcherState(status: "sleeping", watching: false, reason: "start_skipped_sleeping")
            return
        }
        if let existing = watchTask, !existing.isCancelled {
            return
        }
        watchTask?.cancel()
        let token = UUID()
        watchTaskToken = token
        consecutivePollFailures = 0
        updateWatcherState(status: "reconnecting", watching: true, reason: "start")
        watchTask = Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                if self.watchTaskToken == token {
                    self.watchTask = nil
                    self.watchTaskToken = nil
                    let nextStatus = self.isSleeping ? "sleeping" : "stopped"
                    self.updateWatcherState(status: nextStatus, watching: false, reason: "loop_exit")
                }
            }
            await self.autoArmBlindDelegateIfConfigured(force: true)
            guard !Task.isCancelled, !self.isSleeping, self.watchTaskToken == token else { return }
            await self.runWatchLoop(taskToken: token)
        }
    }

    func stop() {
        watchTaskToken = nil
        watchTask?.cancel()
        watchTask = nil
        refreshPendingTask?.cancel()
        refreshPendingTask = nil
        updateWatcherState(status: "stopped", watching: false, reason: "stop")
        dismissPanel()
    }

    func setSleeping(_ sleeping: Bool) {
        isSleeping = sleeping
        if sleeping {
            watchTaskToken = nil
            watchTask?.cancel()
            watchTask = nil
            refreshPendingTask?.cancel()
            refreshPendingTask = nil
            updateWatcherState(status: "sleeping", watching: false, reason: "system_sleep")
        } else {
            start()
        }
    }

    @discardableResult
    func saveMasterPassphraseToKeychain(_ passphrase: String, alsoEnableBlindDelegate: Bool = true) -> Bool {
        let ok = VaultKeychainHelper.savePassphrase(passphrase, account: keychainAccount)
        hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: keychainAccount)
        if ok && alsoEnableBlindDelegate {
            _ = VaultKeychainHelper.saveBlindDelegatePassphrase(passphrase, account: keychainAccount)
            blindDelegateEnabledInKeychain = VaultKeychainHelper.isBlindDelegateEnabled(account: keychainAccount)
            userFullLocked = false
            serverDisarmedByOwner = false
            autoArmAuthRejected = false
            Task { @MainActor [weak self] in
                guard let self else { return }
                let res = await self.postBlindDelegateArm(passphrase: passphrase)
                if res.ok {
                    self.blindDelegateArmed = true
                }
            }
        }
        return ok
    }

    func clearStoredKeychainPassphrase() {
        VaultKeychainHelper.deletePassphrase(account: keychainAccount)
        VaultKeychainHelper.deleteBlindDelegatePassphrase(account: keychainAccount)
        hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: keychainAccount)
        blindDelegateEnabledInKeychain = false
        autoArmAuthRejected = false
    }

    /// Silently arms RAM-only T3 non-plaintext blind delegation if the owner previously opted in.
    /// NEVER unlocks plaintext Vault UI (`unlock_ui: false`), and strictly respects explicit owner full-lock/disarm.
    func autoArmBlindDelegateIfConfigured(force: Bool = false) async {
        blindDelegateEnabledInKeychain = VaultKeychainHelper.isBlindDelegateEnabled(account: keychainAccount)
        guard blindDelegateEnabledInKeychain,
              !userFullLocked,
              !serverDisarmedByOwner,
              !autoArmAuthRejected
        else { return }
        let now = Date()
        if !force && now.timeIntervalSince(lastAutoArmAttemptAt) < 1.5 {
            return
        }
        lastAutoArmAttemptAt = now
        guard let pw = VaultKeychainHelper.readBlindDelegatePassphraseSilently(account: keychainAccount)
        else { return }
        let res = await postBlindDelegateArm(passphrase: pw)
        if res.ok {
            blindDelegateArmed = true
            autoArmAuthRejected = false
        } else if res.statusCode == 401 || res.statusCode == 403 {
            // Stop retrying if the stored Keychain passphrase no longer matches the Vault master key.
            autoArmAuthRejected = true
        }
    }

    func unlockWithTouchID(
        reason: String = "使用 Touch ID 解锁本地 Raw Memory 加密资料库"
    ) async -> (ok: Bool, ownerToken: String, error: String) {
        guard !isUnlockingVault else { return (false, "", "正在验证中…") }
        hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: keychainAccount)
        guard hasKeychainPassphrase else {
            return (false, "", "尚未在 macOS 钥匙串保存主口令，请先输入一次主口令并勾选保存")
        }
        isUnlockingVault = true
        defer { isUnlockingVault = false }

        let bio = await VaultKeychainHelper.retrieveWithBiometrics(account: keychainAccount, reason: reason)
        guard let pw = bio.passphrase, !pw.isEmpty else {
            return (false, "", bio.error ?? "Touch ID 验证失败")
        }

        let url = engine.baseURL.appendingPathComponent("api/vault/unlock")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["passphrase": pw])
        do {
            let (data, resp) = try await longPollSession.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 500
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            if code == 200 {
                vaultUnlocked = true
                userFullLocked = false
                serverDisarmedByOwner = false
                autoArmAuthRejected = false
                let armed = obj["blind_delegate_armed"] as? Bool ?? false
                if armed {
                    blindDelegateArmed = true
                    if !VaultKeychainHelper.isBlindDelegateEnabled(account: keychainAccount) {
                        _ = VaultKeychainHelper.saveBlindDelegatePassphrase(pw, account: keychainAccount)
                        blindDelegateEnabledInKeychain = VaultKeychainHelper.isBlindDelegateEnabled(account: keychainAccount)
                    }
                }
                let token = obj["owner_token"] as? String ?? ""
                return (true, token, "")
            }
            return (false, "", obj["detail"] as? String ?? "解锁失败（HTTP \(code)）")
        } catch {
            return (false, "", error.localizedDescription)
        }
    }

    func enableBlindDelegate(passphrase: String?) async -> (ok: Bool, error: String) {
        var pwToUse: String? = (passphrase?.isEmpty == false) ? passphrase : nil
        if pwToUse == nil {
            hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: keychainAccount)
            guard hasKeychainPassphrase else {
                return (false, "请先将主口令存入 macOS 钥匙串（或在解锁时勾选保存）以支持重启自动盲用托管")
            }
            let bio = await VaultKeychainHelper.retrieveWithBiometrics(
                account: keychainAccount,
                reason: "启用 Vault 锁定态 T3 非明文盲用托管（明文库仍保持锁定）"
            )
            guard let pw = bio.passphrase, !pw.isEmpty else {
                return (false, bio.error ?? "Touch ID 验证已取消")
            }
            pwToUse = pw
        }

        guard let pw = pwToUse, !pw.isEmpty else {
            return (false, "缺少 Vault 主口令")
        }

        let res = await postBlindDelegateArm(passphrase: pw)
        guard res.ok else {
            return (false, res.error.isEmpty ? "启用盲用托管失败" : res.error)
        }
        _ = VaultKeychainHelper.savePassphrase(pw, account: keychainAccount)
        _ = VaultKeychainHelper.saveBlindDelegatePassphrase(pw, account: keychainAccount)
        hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: keychainAccount)
        blindDelegateEnabledInKeychain = VaultKeychainHelper.isBlindDelegateEnabled(account: keychainAccount)
        userFullLocked = false
        serverDisarmedByOwner = false
        autoArmAuthRejected = false
        blindDelegateArmed = true
        return (true, "")
    }

    func disableBlindDelegate() async -> Bool {
        VaultKeychainHelper.deleteBlindDelegatePassphrase(account: keychainAccount)
        blindDelegateEnabledInKeychain = false
        userFullLocked = true
        let url = engine.baseURL.appendingPathComponent("api/vault/blind-delegate/disarm")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        do {
            let (_, resp) = try await longPollSession.data(for: req)
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            if ok {
                blindDelegateArmed = false
                serverDisarmedByOwner = true
            }
            return ok
        } catch {
            return false
        }
    }

    func lockVault(fullLock: Bool = false) async -> Bool {
        let url = engine.baseURL.appendingPathComponent("api/vault/lock")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["full_lock": fullLock])
        do {
            let (_, resp) = try await longPollSession.data(for: req)
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            if ok {
                vaultUnlocked = false
                if fullLock {
                    blindDelegateArmed = false
                    userFullLocked = true
                    serverDisarmedByOwner = true
                }
            }
            return ok
        } catch {
            return false
        }
    }

    private func runWatchLoop(taskToken: UUID) async {
        while !Task.isCancelled && !isSleeping && watchTaskToken == taskToken {
            if !blindDelegateArmed && !userFullLocked && !serverDisarmedByOwner && !autoArmAuthRejected && blindDelegateEnabledInKeychain {
                await self.autoArmBlindDelegateIfConfigured()
                guard !Task.isCancelled, !isSleeping, watchTaskToken == taskToken else { break }
            }
            // Use an immediate probe (timeout_seconds=0) while connecting/reconnecting so status flips to
            // "active" and any queued approvals appear without waiting 25s, then switch to 25s zero-CPU long-poll.
            let pollTimeout = (watcherStatus == "active") ? 25 : 0
            let result = await fetchPendingWait(sinceSeq: lastSeq, timeoutSeconds: pollTimeout)
            guard !Task.isCancelled, !isSleeping, watchTaskToken == taskToken else { break }
            if let res = result {
                self.consecutivePollFailures = 0
                self.updateWatcherState(status: "active", watching: true, reason: "connected")
                self.lastSeq = res.seq
                self.vaultUnlocked = res.vaultUnlocked
                self.blindDelegateArmed = res.blindDelegateArmed
                self.serverDisarmedByOwner = res.blindDelegateDisarmedByOwner
                self.pendingRequests = res.pending
                self.hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: keychainAccount)
                self.blindDelegateEnabledInKeychain = VaultKeychainHelper.isBlindDelegateEnabled(account: keychainAccount)
                if !res.blindDelegateArmed && !userFullLocked && !res.blindDelegateDisarmedByOwner && !autoArmAuthRejected && blindDelegateEnabledInKeychain {
                    await self.autoArmBlindDelegateIfConfigured()
                    guard !Task.isCancelled, !isSleeping, watchTaskToken == taskToken else { break }
                }
                let newIds = res.pending.map(\.id).filter { !seenPopupIds.contains($0) }
                if !newIds.isEmpty {
                    for nid in newIds { seenPopupIds.insert(nid) }
                    showApprovalPanel()
                } else if res.pending.isEmpty && approvedGrantFields.isEmpty && panel != nil {
                    dismissPanel()
                }
            } else {
                // Engine offline or restarting: reset sequence & stale server-side disarm state, then retry with bounded 2s-5s backoff.
                self.consecutivePollFailures += 1
                self.lastSeq = 0
                self.serverDisarmedByOwner = false
                self.updateWatcherState(status: "reconnecting", watching: true, reason: "poll_failed")
                let backoffNs: UInt64 = self.consecutivePollFailures <= 3
                    ? Self.initialReconnectBackoffNs
                    : Self.maxReconnectBackoffNs
                try? await Task.sleep(nanoseconds: backoffNs)
            }
        }
    }

    private func refreshPendingNow() {
        refreshPendingTask?.cancel()
        refreshPendingTask = Task { @MainActor [weak self] in
            guard let self else { return }
            guard let res = await self.fetchPendingWait(sinceSeq: 0, timeoutSeconds: 0) else { return }
            guard !Task.isCancelled, !self.isSleeping, !self.isDeciding else { return }
            if self.watcherStatus == "active" && res.seq < self.lastSeq {
                return
            }
            self.lastSeq = res.seq
            self.vaultUnlocked = res.vaultUnlocked
            self.blindDelegateArmed = res.blindDelegateArmed
            self.serverDisarmedByOwner = res.blindDelegateDisarmedByOwner
            self.pendingRequests = res.pending
            if self.panel != nil {
                for rid in res.pending.map(\.id) {
                    self.seenPopupIds.insert(rid)
                }
            }
        }
    }

    private func capturePreviousFrontmostAppIfNeeded(refresh: Bool = false) {
        guard refresh || previousFrontmostApp == nil else { return }
        guard let front = NSWorkspace.shared.frontmostApplication else { return }
        if front.processIdentifier != ProcessInfo.processInfo.processIdentifier {
            previousFrontmostApp = front
        }
    }

    private func yieldAndActivate(_ app: NSRunningApplication) {
        if NSApp.isActive {
            NSApp.yieldActivation(to: app)
        }
        app.activate()
    }

    private func yieldMainAppFocusWhileKeepingPanelFloating() {
        guard let app = previousFrontmostApp, !app.isTerminated else { return }
        let selfPid = ProcessInfo.processInfo.processIdentifier
        let frontPid = NSWorkspace.shared.frontmostApplication?.processIdentifier
        if NSApp.isActive || frontPid == selfPid {
            yieldAndActivate(app)
            panel?.orderFrontRegardless()
        }
        // Also guard against delayed LocalAuthentication sheet dismissal bouncing focus back to RawMemoryApp.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.10) { [weak self] in
            guard let self, let activePanel = self.panel, !app.isTerminated else { return }
            let delayedFrontPid = NSWorkspace.shared.frontmostApplication?.processIdentifier
            if NSApp.isActive || delayedFrontPid == selfPid {
                self.yieldAndActivate(app)
                activePanel.orderFrontRegardless()
            }
        }
    }

    private func restorePreviousAppFocusIfNeeded(_ app: NSRunningApplication?) {
        guard let app, !app.isTerminated else { return }
        pendingFocusRestoreWorkItem?.cancel()
        pendingFocusRestoreWorkItem = nil
        let selfPid = ProcessInfo.processInfo.processIdentifier
        let frontPid = NSWorkspace.shared.frontmostApplication?.processIdentifier
        if NSApp.isActive || frontPid == nil || frontPid == selfPid {
            yieldAndActivate(app)
        }
        // Handle asynchronous LocalAuthentication (Touch ID) sheet dismissal which can briefly bounce focus back.
        let workItem = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.pendingFocusRestoreWorkItem = nil
            guard self.panel == nil, !app.isTerminated else { return }
            let delayedFrontPid = NSWorkspace.shared.frontmostApplication?.processIdentifier
            if NSApp.isActive || delayedFrontPid == selfPid {
                self.yieldAndActivate(app)
            }
        }
        pendingFocusRestoreWorkItem = workItem
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.10, execute: workItem)
    }

    private func positionPanelOnActiveScreen(_ p: NSPanel) {
        p.layoutIfNeeded()
        let mouseLoc = NSEvent.mouseLocation
        let screen = NSScreen.screens.first(where: { NSMouseInRect(mouseLoc, $0.frame, false) }) ?? NSScreen.main
        if let vf = screen?.visibleFrame {
            let size = p.frame.size
            let x = vf.midX - size.width / 2.0
            let y = vf.midY - size.height / 2.0 + min(48.0, vf.height * 0.06)
            p.setFrameOrigin(NSPoint(x: round(x), y: round(y)))
        } else {
            p.center()
        }
    }

    func showApprovalPanel() {
        pendingFocusRestoreWorkItem?.cancel()
        pendingFocusRestoreWorkItem = nil
        hasKeychainPassphrase = VaultKeychainHelper.hasStoredPassphrase(account: keychainAccount)
        errorMessage = ""
        if pendingRequests.isEmpty && approvedGrantFields.isEmpty {
            refreshPendingNow()
        }
        if let existing = panel {
            existing.orderFrontRegardless()
            existing.makeKey()
            return
        }
        capturePreviousFrontmostAppIfNeeded()
        let view = VaultApprovalPanelView(coordinator: self)
        let host = NSHostingController(rootView: view)
        host.sizingOptions = [.intrinsicContentSize, .preferredContentSize]
        host.safeAreaRegions = []
        let p = VaultApprovalPanel(
            contentRect: NSRect(x: 0, y: 0, width: 392, height: 220),
            styleMask: [.titled, .closable, .fullSizeContentView, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        p.title = "Raw Memory Vault · 安全审批"
        p.titleVisibility = .hidden
        p.titlebarAppearsTransparent = true
        p.isMovableByWindowBackground = true
        p.isFloatingPanel = true
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = false
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = true
        p.level = .floating
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        p.standardWindowButton(.closeButton)?.isHidden = true
        p.standardWindowButton(.miniaturizeButton)?.isHidden = true
        p.standardWindowButton(.zoomButton)?.isHidden = true
        p.contentViewController = host
        let fit = host.sizeThatFits(in: NSSize(width: 392, height: CGFloat.greatestFiniteMagnitude))
        if fit.width > 0 && fit.height > 0 {
            p.setContentSize(fit)
        }
        let closeDelegate = VaultApprovalPanelDelegate { [weak self] in
            self?.handlePanelDidCloseExternally()
        }
        p.delegate = closeDelegate
        self.panelCloseDelegate = closeDelegate
        self.panel = p
        positionPanelOnActiveScreen(p)
        // Non-activating floating panel: brings ONLY the approval sheet forward without activating RawMemoryApp's main window.
        p.orderFrontRegardless()
        p.makeKey()
    }

    private func handlePanelDidCloseExternally() {
        let appToRestore = previousFrontmostApp
        previousFrontmostApp = nil
        panelCloseDelegate = nil
        panel = nil
        approvedGrantOrigin = ""
        approvedGrantFields = []
        copiedFieldKey = ""
        errorMessage = ""
        if let appToRestore {
            restorePreviousAppFocusIfNeeded(appToRestore)
        }
    }

    func dismissPanel() {
        guard panel != nil
            || previousFrontmostApp != nil
            || !approvedGrantFields.isEmpty
            || !approvedGrantOrigin.isEmpty
            || !copiedFieldKey.isEmpty
            || !errorMessage.isEmpty
        else { return }
        let appToRestore = previousFrontmostApp
        previousFrontmostApp = nil
        let closingPanel = panel
        panel = nil
        panelCloseDelegate = nil
        approvedGrantOrigin = ""
        approvedGrantFields = []
        copiedFieldKey = ""
        errorMessage = ""
        closingPanel?.delegate = nil
        closingPanel?.orderOut(nil)
        closingPanel?.close()
        if let appToRestore {
            restorePreviousAppFocusIfNeeded(appToRestore)
        }
    }

    func approveRequest(
        _ req: VaultPendingRequest,
        selectedFields: [String],
        selectedAttachmentIds: [String]? = nil,
        manualPassphrase: String,
        saveToKeychain: Bool,
        useTouchID: Bool,
        trustOrigin: Bool = false
    ) async {
        guard !isDeciding else { return }
        isDeciding = true
        errorMessage = ""
        defer { isDeciding = false }

        var passphraseToSend: String? = manualPassphrase.isEmpty ? nil : manualPassphrase
        if useTouchID {
            capturePreviousFrontmostAppIfNeeded(refresh: true)
            let trimmedPurpose = req.purpose.trimmingCharacters(in: .whitespacesAndNewlines)
            let reason = trimmedPurpose.isEmpty
                ? "批准 \(req.formattedAgentName) 使用本地加密资料"
                : "批准 \(req.formattedAgentName) 使用本地加密资料（\(trimmedPurpose)）"
            let res = await VaultKeychainHelper.retrieveWithBiometrics(account: keychainAccount, reason: reason)
            guard let pw = res.passphrase else {
                errorMessage = res.error ?? "Touch ID 验证失败"
                yieldMainAppFocusWhileKeepingPanelFloating()
                return
            }
            passphraseToSend = pw
        }

        guard let pw = passphraseToSend, !pw.isEmpty else {
            errorMessage = "请输入 Vault 主口令或使用 Touch ID 批准"
            return
        }

        let res = await submitDecision(
            requestId: req.id,
            approve: true,
            passphrase: pw,
            approvedFields: selectedFields,
            approvedAttachmentIds: selectedAttachmentIds,
            trustOrigin: trustOrigin
        )
        if !res.ok {
            errorMessage = res.error.isEmpty ? "审批失败（请确认主口令是否正确）" : res.error
            if useTouchID {
                yieldMainAppFocusWhileKeepingPanelFloating()
            }
            return
        }

        if saveToKeychain && !manualPassphrase.isEmpty {
            _ = VaultKeychainHelper.savePassphrase(pw, account: keychainAccount)
            hasKeychainPassphrase = true
        }

        pendingRequests.removeAll { $0.id == req.id }

        // If this was a T3 blind_grant, load owner-only concealed copy helper (never exposed to AI)
        if req.mode == "blind_grant", let gid = res.grantId, !gid.isEmpty {
            if let peek = await fetchOwnerGrantPeek(grantId: gid, passphrase: pw) {
                approvedGrantOrigin = peek.boundOrigin
                approvedGrantFields = peek.fields
                if useTouchID {
                    yieldMainAppFocusWhileKeepingPanelFloating()
                }
                return
            }
        }

        if pendingRequests.isEmpty {
            dismissPanel()
        } else if useTouchID {
            yieldMainAppFocusWhileKeepingPanelFloating()
        }
    }

    func denyRequest(_ req: VaultPendingRequest) async {
        guard !isDeciding else { return }
        isDeciding = true
        errorMessage = ""
        defer { isDeciding = false }
        _ = await submitDecision(requestId: req.id, approve: false, passphrase: nil, approvedFields: nil, trustOrigin: false)
        pendingRequests.removeAll { $0.id == req.id }
        if pendingRequests.isEmpty && approvedGrantFields.isEmpty {
            dismissPanel()
        }
    }

    func copyConcealedField(_ f: VaultConcealedField) {
        VaultConcealedClipboard.copyConcealed(f.value, clearAfterSeconds: 20.0)
        copiedFieldKey = f.key
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) { [weak self] in
            if self?.copiedFieldKey == f.key {
                self?.copiedFieldKey = ""
            }
        }
    }

    // MARK: - Loopback HTTP Calls

    private func postBlindDelegateArm(passphrase: String) async -> (ok: Bool, statusCode: Int, error: String) {
        let url = engine.baseURL.appendingPathComponent("api/vault/blind-delegate/arm")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: [
            "passphrase": passphrase,
            "unlock_ui": false,
        ])
        do {
            let (data, resp) = try await longPollSession.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 500
            if code == 200 {
                return (true, code, "")
            }
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            return (false, code, obj["detail"] as? String ?? "HTTP \(code)")
        } catch {
            return (false, 0, error.localizedDescription)
        }
    }

    private func fetchPendingWait(
        sinceSeq: Int,
        timeoutSeconds: Int
    ) async -> (
        seq: Int,
        vaultUnlocked: Bool,
        blindDelegateArmed: Bool,
        blindDelegateDisarmedByOwner: Bool,
        pending: [VaultPendingRequest]
    )? {
        guard var comps = URLComponents(
            url: engine.baseURL.appendingPathComponent("api/vault/requests/wait"),
            resolvingAgainstBaseURL: false
        ) else { return nil }
        comps.queryItems = [
            URLQueryItem(name: "since_seq", value: "\(sinceSeq)"),
            URLQueryItem(name: "timeout_seconds", value: "\(timeoutSeconds)"),
        ]
        guard let url = comps.url else { return nil }
        do {
            let (data, resp) = try await longPollSession.data(from: url)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            else { return nil }
            let seq = obj["seq"] as? Int ?? sinceSeq
            let unlocked = obj["vault_unlocked"] as? Bool ?? false
            let armed = obj["blind_delegate_armed"] as? Bool ?? false
            let disarmedByOwner = obj["blind_delegate_disarmed_by_owner"] as? Bool ?? false
            let arr = obj["pending"] as? [[String: Any]] ?? []
            let parsed: [VaultPendingRequest] = arr.compactMap { row in
                guard let rid = row["id"] as? String else { return nil }
                let rawAtts = row["attachment_summaries"] as? [[String: Any]] ?? []
                let parsedAtts: [VaultAttachmentSummary] = rawAtts.compactMap { item in
                    guard let aid = (item["attachment_id"] as? String) ?? (item["id"] as? String),
                          !aid.isEmpty
                    else { return nil }
                    return VaultAttachmentSummary(
                        attachmentId: aid,
                        recordId: item["record_id"] as? String ?? "",
                        recordTitle: item["record_title"] as? String ?? "",
                        slot: item["slot"] as? String ?? "custom",
                        slotLabel: item["slot_label"] as? String ?? "",
                        label: item["label"] as? String ?? "",
                        filename: item["filename"] as? String ?? "",
                        mimeType: item["mime_type"] as? String ?? "",
                        byteSize: (item["byte_size"] as? NSNumber)?.intValue ?? 0
                    )
                }
                let ttlVal = (row["file_ttl_seconds"] as? NSNumber)?.intValue
                    ?? (row["ttl_seconds"] as? NSNumber)?.intValue
                    ?? 90
                return VaultPendingRequest(
                    id: rid,
                    mode: row["mode"] as? String ?? "scoped_fields",
                    agentName: row["agent_name"] as? String ?? "agent",
                    subjectId: row["subject_id"] as? String ?? "self",
                    recordId: row["record_id"] as? String ?? "",
                    requestedFields: row["requested_fields"] as? [String] ?? [],
                    requestedFieldLabels: row["requested_field_labels"] as? [String: String] ?? [:],
                    purpose: row["purpose"] as? String ?? "",
                    targetOrigin: row["target_origin"] as? String ?? "",
                    command: row["command"] as? [String] ?? [],
                    copyTtlSeconds: (row["copy_ttl_seconds"] as? NSNumber)?.intValue ?? 30,
                    httpMethod: row["http_method"] as? String ?? "",
                    httpUrl: row["http_url"] as? String ?? "",
                    attachmentSummaries: parsedAtts,
                    deliveryMode: row["delivery_mode"] as? String ?? "",
                    watermark: row["watermark"] as? Bool ?? false,
                    watermarkText: row["watermark_text"] as? String ?? "",
                    ttlSeconds: ttlVal,
                    createdAt: (row["created_at"] as? NSNumber)?.int64Value ?? 0,
                    expiresAt: (row["expires_at"] as? NSNumber)?.int64Value ?? 0
                )
            }
            return (seq, unlocked, armed, disarmedByOwner, parsed)
        } catch {
            return nil
        }
    }

    private func submitDecision(
        requestId: String,
        approve: Bool,
        passphrase: String?,
        approvedFields: [String]?,
        approvedAttachmentIds: [String]? = nil,
        trustOrigin: Bool
    ) async -> (ok: Bool, error: String, grantId: String?) {
        let url = engine.baseURL.appendingPathComponent("api/vault/requests/\(requestId)/decide")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = [
            "approve": approve,
            "keep_unlocked": true,
            "trust_origin": trustOrigin,
            "decider": "native_macos_owner",
        ]
        if let pw = passphrase { body["passphrase"] = pw }
        if let fields = approvedFields { body["approved_fields"] = fields }
        if let attIds = approvedAttachmentIds { body["approved_attachment_ids"] = attIds }
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (data, resp) = try await longPollSession.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 500
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            if code == 200 {
                return (true, "", obj["grant_id"] as? String)
            }
            return (false, obj["detail"] as? String ?? "HTTP \(code)", nil)
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }

    private func fetchOwnerGrantPeek(
        grantId: String,
        passphrase: String
    ) async -> (boundOrigin: String, fields: [VaultConcealedField])? {
        let url = engine.baseURL.appendingPathComponent("api/vault/grants/\(grantId)/owner-peek")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["passphrase": passphrase])
        do {
            let (data, resp) = try await longPollSession.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let fieldsDict = obj["fields"] as? [String: Any]
            else { return nil }
            let labels = obj["field_labels"] as? [String: String] ?? [:]
            let origin = obj["bound_origin"] as? String ?? ""
            let items: [VaultConcealedField] = fieldsDict.keys.sorted().map { k in
                let rawVal = fieldsDict[k]
                let strVal: String
                if let s = rawVal as? String {
                    strVal = s
                } else if let d = try? JSONSerialization.data(withJSONObject: rawVal ?? ""),
                          let s = String(data: d, encoding: .utf8)
                {
                    strVal = s
                } else {
                    strVal = "\(rawVal ?? "")"
                }
                return VaultConcealedField(
                    key: k,
                    label: VaultPendingRequest.humanizedFieldLabel(for: k, labels: labels),
                    value: strVal
                )
            }
            return (origin, items)
        } catch {
            return nil
        }
    }
}

private final class VaultApprovalPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

@MainActor
private final class VaultApprovalPanelDelegate: NSObject, NSWindowDelegate {
    private let onClose: () -> Void

    init(onClose: @escaping () -> Void) {
        self.onClose = onClose
    }

    func windowWillClose(_ notification: Notification) {
        onClose()
    }
}

private struct VaultApprovalPanelView: View {
    @ObservedObject var coordinator: VaultApprovalCoordinator
    @State private var checkedFields: Set<String> = []
    @State private var checkedAttachments: Set<String> = []
    @State private var currentReqId: String = ""
    @State private var passphrase: String = ""
    @State private var saveToKeychain: Bool = true
    @State private var trustOrigin: Bool = false
    @State private var showManualPassphrase: Bool = false
    @FocusState private var passphraseFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !coordinator.approvedGrantFields.isEmpty {
                approvedGrantSuccessView
            } else if let req = coordinator.pendingRequests.first {
                pendingRequestView(req)
                    .onAppear { syncSelection(for: req) }
                    .onChange(of: req.id) { _, _ in syncSelection(for: req) }
                    .onChange(of: coordinator.hasKeychainPassphrase) { _, hasKeychain in
                        if !hasKeychain { showManualPassphrase = true }
                    }
            } else {
                emptyStateView
            }
        }
        .padding(18)
        .frame(width: 392)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.10), lineWidth: 1)
        )
        .fixedSize(horizontal: true, vertical: true)
    }

    private func syncSelection(for req: VaultPendingRequest) {
        if currentReqId != req.id {
            currentReqId = req.id
            checkedFields = Set(req.requestedFields)
            checkedAttachments = Set(req.attachmentSummaries.map(\.attachmentId))
            passphrase = ""
            trustOrigin = false
            showManualPassphrase = !coordinator.hasKeychainPassphrase
            passphraseFocused = !coordinator.hasKeychainPassphrase
        }
    }

    private func canApprove(_ req: VaultPendingRequest, requirePassphrase: Bool) -> Bool {
        if coordinator.isDeciding { return false }
        if !req.requestedFields.isEmpty && checkedFields.isEmpty { return false }
        if req.isScopedFileMode && !req.attachmentSummaries.isEmpty && checkedAttachments.isEmpty { return false }
        if requirePassphrase && passphrase.isEmpty { return false }
        return true
    }

    private var emptyStateView: some View {
        VStack(spacing: 10) {
            Image(systemName: "checkmark.shield")
                .font(.system(size: 24, weight: .medium))
                .foregroundStyle(.secondary)
            Text("当前没有待审批的 Vault 请求")
                .font(.system(size: 13.5, weight: .semibold))
            Button("关闭") { coordinator.dismissPanel() }
                .buttonStyle(.borderedProminent)
                .controlSize(.regular)
                .keyboardShortcut(.escape, modifiers: [])
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 12)
    }

    @ViewBuilder
    private func pendingRequestView(_ req: VaultPendingRequest) -> some View {
        let usingManualMode = !coordinator.hasKeychainPassphrase || showManualPassphrase
        let queueSuffix = coordinator.pendingRequests.count > 1 ? " · 队列共 \(coordinator.pendingRequests.count) 项" : ""

        HStack(alignment: .center, spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.primary.opacity(0.07))
                    .frame(width: 32, height: 32)
                Image(systemName: req.isScopedFileMode ? "doc.viewfinder" : (req.isBlindMode ? "lock.shield" : "key.fill"))
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(Color.primary.opacity(0.85))
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(req.modeBadgeTitle)
                    .font(.system(size: 13.5, weight: .semibold))
                    .lineLimit(1)
                Text("\(req.formattedAgentName) 请求访问\(queueSuffix)")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            Spacer(minLength: 6)
            Button {
                coordinator.dismissPanel()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
                    .frame(width: 22, height: 22)
                    .background(Color.primary.opacity(0.06), in: Circle())
            }
            .buttonStyle(.plain)
            .help("稍后处理")
            .accessibilityLabel("关闭")
        }

        // Purpose & bound origin summary card
        VStack(alignment: .leading, spacing: 8) {
            Text(req.purpose.isEmpty ? "申请单次访问本地加密资料" : req.purpose)
                .font(.system(size: 12.5))
                .foregroundStyle(.primary)
                .fixedSize(horizontal: false, vertical: true)

            if !req.targetOrigin.isEmpty {
                HStack(spacing: 5) {
                    Image(systemName: "globe")
                        .font(.system(size: 10.5))
                        .foregroundStyle(.secondary)
                    Text(req.targetOrigin)
                        .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Color.accentColor)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.accentColor.opacity(0.10), in: Capsule())
            }

            if req.mode == "blind_exec" && !req.command.isEmpty {
                Text(req.command.joined(separator: " "))
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(3)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 7))
            } else if req.mode == "blind_http" && !req.httpUrl.isEmpty {
                Text("\(req.httpMethod.isEmpty ? "GET" : req.httpMethod) \(req.httpUrl)")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 7))
            } else if req.mode == "blind_copy" {
                Text("批准后仅写入防采集剪贴板（\(req.copyTtlSeconds)s 后自动清空，明文永不给 AI）")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.06), lineWidth: 1)
        )

        // Human-readable requested fields & attachments (capped height with scroll when tall)
        if !req.requestedFields.isEmpty || req.isScopedFileMode || !req.attachmentSummaries.isEmpty {
            let needsScroll = req.requestedFields.count + req.attachmentSummaries.count > 5
            Group {
                if needsScroll {
                    ScrollView {
                        requestedItemsContent(req)
                    }
                    .frame(maxHeight: 196)
                } else {
                    requestedItemsContent(req)
                }
            }
        }

        if req.mode == "blind_grant" && !req.targetOrigin.isEmpty {
            Toggle("以后信任 \(req.targetOrigin)（下次对话声明可直接盲用）", isOn: $trustOrigin)
                .toggleStyle(.checkbox)
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
        }

        if !coordinator.errorMessage.isEmpty {
            Text(coordinator.errorMessage)
                .font(.system(size: 11.5))
                .foregroundStyle(.red)
                .fixedSize(horizontal: false, vertical: true)
        }

        // Primary actions: Touch ID-first when Keychain passphrase is stored; manual passphrase collapsed on demand
        VStack(alignment: .leading, spacing: 8) {
            if usingManualMode {
                HStack(spacing: 8) {
                    SecureField("输入 Vault 主口令", text: $passphrase)
                        .textFieldStyle(.roundedBorder)
                        .focused($passphraseFocused)
                        .onSubmit {
                            guard canApprove(req, requirePassphrase: true) else { return }
                            Task {
                                await coordinator.approveRequest(
                                    req,
                                    selectedFields: Array(checkedFields),
                                    selectedAttachmentIds: req.isScopedFileMode ? Array(checkedAttachments) : nil,
                                    manualPassphrase: passphrase,
                                    saveToKeychain: saveToKeychain,
                                    useTouchID: false,
                                    trustOrigin: trustOrigin
                                )
                            }
                        }

                    Button(req.isBlindMode ? "口令批准" : "批准") {
                        Task {
                            await coordinator.approveRequest(
                                req,
                                selectedFields: Array(checkedFields),
                                selectedAttachmentIds: req.isScopedFileMode ? Array(checkedAttachments) : nil,
                                manualPassphrase: passphrase,
                                saveToKeychain: saveToKeychain,
                                useTouchID: false,
                                trustOrigin: trustOrigin
                            )
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(!canApprove(req, requirePassphrase: true))
                }

                if !coordinator.hasKeychainPassphrase {
                    Toggle("存入本机钥匙串，下次直接 Touch ID 一键审批", isOn: $saveToKeychain)
                        .toggleStyle(.checkbox)
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }

                HStack {
                    Button("拒绝") {
                        Task { await coordinator.denyRequest(req) }
                    }
                    .buttonStyle(.bordered)
                    .keyboardShortcut(.escape, modifiers: [])
                    .disabled(coordinator.isDeciding)

                    Spacer()

                    if coordinator.hasKeychainPassphrase {
                        Button("改用 Touch ID") {
                            showManualPassphrase = false
                            passphrase = ""
                        }
                        .buttonStyle(.plain)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                    }

                    Button("稍后处理") { coordinator.dismissPanel() }
                        .buttonStyle(.plain)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                }
                .padding(.top, 2)
            } else {
                HStack(spacing: 8) {
                    Button("拒绝") {
                        Task { await coordinator.denyRequest(req) }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .keyboardShortcut(.escape, modifiers: [])
                    .disabled(coordinator.isDeciding)

                    Button {
                        Task {
                            await coordinator.approveRequest(
                                req,
                                selectedFields: Array(checkedFields),
                                selectedAttachmentIds: req.isScopedFileMode ? Array(checkedAttachments) : nil,
                                manualPassphrase: "",
                                saveToKeychain: false,
                                useTouchID: true,
                                trustOrigin: trustOrigin
                            )
                        }
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "touchid")
                            Text(req.isBlindMode ? "Touch ID 批准盲用" : "Touch ID 批准")
                                .fontWeight(.semibold)
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(!canApprove(req, requirePassphrase: false))
                }

                HStack {
                    Button("改用主口令输入") {
                        showManualPassphrase = true
                        DispatchQueue.main.async {
                            passphraseFocused = true
                        }
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)

                    Spacer()

                    Button("稍后处理") { coordinator.dismissPanel() }
                        .buttonStyle(.plain)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                }
                .padding(.top, 2)
            }
        }
    }

    @ViewBuilder
    private func requestedItemsContent(_ req: VaultPendingRequest) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if !req.requestedFields.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("允许本次放行的信息")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                    ForEach(req.requestedFields, id: \.self) { fk in
                        Toggle(isOn: Binding(
                            get: { checkedFields.contains(fk) },
                            set: { on in
                                if on { checkedFields.insert(fk) } else { checkedFields.remove(fk) }
                            }
                        )) {
                            Text(req.displayFieldLabel(for: fk))
                                .font(.system(size: 12.5, weight: .medium))
                        }
                        .toggleStyle(.checkbox)
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.primary.opacity(0.035), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
            }

            if req.isScopedFileMode || !req.attachmentSummaries.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(req.isScopedFileMode ? "允许本次临时交付的证件原件" : "涉及的加密证件原件")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                    ForEach(req.attachmentSummaries) { att in
                        if req.isScopedFileMode {
                            Toggle(isOn: Binding(
                                get: { checkedAttachments.contains(att.attachmentId) },
                                set: { on in
                                    if on { checkedAttachments.insert(att.attachmentId) } else { checkedAttachments.remove(att.attachmentId) }
                                }
                            )) {
                                attachmentSummaryRow(att)
                            }
                            .toggleStyle(.checkbox)
                        } else {
                            attachmentSummaryRow(att)
                        }
                    }
                    HStack(spacing: 6) {
                        if req.isScopedFileMode {
                            Text("\(req.ttlSeconds)s 后自动擦除")
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2)
                                .background(Color.primary.opacity(0.07), in: Capsule())
                        }
                        if req.watermark {
                            Text("含动态水印")
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(Color.accentColor)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2)
                                .background(Color.accentColor.opacity(0.12), in: Capsule())
                        }
                    }
                    if req.isScopedFileMode {
                        Text("仅在本地受限临时目录生成只读副本，到期或锁定资料库立即擦除")
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.primary.opacity(0.035), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
            }
        }
    }

    @ViewBuilder
    private func attachmentSummaryRow(_ att: VaultAttachmentSummary) -> some View {
        HStack(spacing: 6) {
            Image(systemName: att.mimeType == "application/pdf" ? "doc.richtext" : "photo")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 1) {
                Text(att.displaySlotTitle)
                    .font(.system(size: 12.5, weight: .medium))
                Text(att.formattedByteSize.isEmpty ? att.filename : "\(att.filename) · \(att.formattedByteSize)")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
    }

    private var approvedGrantSuccessView: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color.green.opacity(0.14))
                        .frame(width: 30, height: 30)
                    Image(systemName: "checkmark.shield.fill")
                        .font(.system(size: 15))
                        .foregroundStyle(.green)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("已签发单次绑定域名盲填令牌")
                        .font(.system(size: 13.5, weight: .semibold))
                    Text("明文从未发送给 AI · 绑定 \(coordinator.approvedGrantOrigin)")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }

            Text("若目标浏览器已安装 MV3 扩展将自动盲填；否则可点下方按钮做防采集安全粘贴（20 秒自动清空）：")
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            VStack(spacing: 4) {
                ForEach(coordinator.approvedGrantFields) { f in
                    HStack {
                        Text(f.label)
                            .font(.system(size: 12.5, weight: .medium))
                        Spacer()
                        Button(coordinator.copiedFieldKey == f.key ? "已安全复制 (20s)" : "安全复制") {
                            coordinator.copyConcealedField(f)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                    .padding(.vertical, 3)
                }
            }
            .padding(10)
            .background(Color.primary.opacity(0.035), in: RoundedRectangle(cornerRadius: 9, style: .continuous))

            HStack {
                Spacer()
                Button("完成并关闭") {
                    coordinator.dismissPanel()
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.escape, modifiers: [])
            }
        }
    }
}
