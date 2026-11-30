import CryptoKit
import Foundation

struct ChannelCountsSummary {
    var total: Int = 0
    var browser: Int = 0
    var clipboard: Int = 0
    var aiChat: Int = 0
    var voice: Int = 0
    var window: Int = 0
    var plugins: Int = 0
}

final class EngineManager {
    let dataDir: URL
    let port: Int
    private var workbenchProcess: Process?
    private var collectorProcess: Process?
    private let session: URLSession

    var baseURL: URL {
        URL(string: "http://127.0.0.1:\(port)")!
    }

    init(dataDir: URL? = nil, port: Int = 8765) {
        if let custom = dataDir {
            self.dataDir = custom
        } else if let env = ProcessInfo.processInfo.environment["CONTEXT_HUB_DATA_DIR"], !env.isEmpty {
            self.dataDir = URL(fileURLWithPath: (env as NSString).expandingTildeInPath)
        } else {
            self.dataDir = FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent(".local/share/context-hub-v2")
        }
        self.port = port
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 4.0
        cfg.timeoutIntervalForResource = 8.0
        self.session = URLSession(configuration: cfg)
    }

    func runtimeBin(_ name: String) -> URL? {
        let candidates = [
            dataDir.appendingPathComponent("runtime/bin/\(name)"),
            FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/bin/\(name)"),
            URL(fileURLWithPath: "/opt/homebrew/bin/\(name)"),
            URL(fileURLWithPath: "/usr/local/bin/\(name)"),
        ]
        for url in candidates {
            if FileManager.default.isExecutableFile(atPath: url.path) {
                return url
            }
        }
        return nil
    }

    func checkHealth() async -> Bool {
        let url = baseURL.appendingPathComponent("api/v2/health")
        do {
            let (_, resp) = try await session.data(from: url)
            return (resp as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }

    /// Ensure Workbench (:8765) is running; attaches seamlessly if LaunchAgent already serves it.
    func ensureRunning() async -> Bool {
        if await checkHealth() {
            return true
        }
        guard workbenchProcess == nil || workbenchProcess?.isRunning == false else {
            return await waitForHealth()
        }
        guard let bin = runtimeBin("raw-memory-eval") else {
            return false
        }
        let logDir = dataDir.appendingPathComponent("logs")
        try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)

        let proc = Process()
        proc.executableURL = bin
        proc.arguments = [
            "workbench",
            "--data-dir", dataDir.path,
            "--host", "127.0.0.1",
            "--port", String(port),
        ]
        var env = ProcessInfo.processInfo.environment
        env["CONTEXT_HUB_DATA_DIR"] = dataDir.path
        env["PYTHONUNBUFFERED"] = "1"
        let stagedExt = dataDir.appendingPathComponent("extensions/browser/dist")
        if FileManager.default.fileExists(atPath: stagedExt.path) {
            env["CONTEXT_BROWSER_EXT_DIST"] = stagedExt.path
        }
        proc.environment = env
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            self.workbenchProcess = proc
            return await waitForHealth()
        } catch {
            return false
        }
    }

    private func waitForHealth() async -> Bool {
        for _ in 0..<24 {
            if await checkHealth() { return true }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
        return false
    }

    func stopOwnedProcesses() {
        if let p = workbenchProcess, p.isRunning {
            p.terminate()
        }
        if let p = collectorProcess, p.isRunning {
            p.terminate()
        }
    }

    func fetchChannelCounts() async -> ChannelCountsSummary? {
        let url = baseURL.appendingPathComponent("api/channels/status")
        do {
            let (data, resp) = try await session.data(from: url)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let channels = obj["channels"] as? [[String: Any]]
            else { return nil }
            var out = ChannelCountsSummary()
            for ch in channels {
                guard let src = ch["source"] as? String,
                      let counts = ch["counts"] as? [String: Any]
                else { continue }
                let tot = counts["total"] as? Int ?? 0
                let isPlugin = (ch["is_plugin"] as? Bool) ?? false
                out.total += tot
                if isPlugin {
                    out.plugins += tot
                } else {
                    switch src {
                    case "browser": out.browser = tot
                    case "clipboard": out.clipboard = tot
                    case "ai_chat": out.aiChat = tot
                    case "voice": out.voice = tot
                    case "window": out.window = tot
                    default: break
                    }
                }
            }
            return out
        } catch {
            return nil
        }
    }

    func triggerCollectorSync(_ collector: String) async -> Bool {
        let url = baseURL.appendingPathComponent("api/channels/sync")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let body: [String: Any] = ["collector": collector, "since_days": 14.0]
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (_, resp) = try await session.data(for: req)
            return (resp as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }

    /// Push native sensor RawEvents directly to local `:8765/api/v2/events/batch`.
    @discardableResult
    func ingestBatch(_ events: [[String: Any]]) async -> Int {
        guard !events.isEmpty else { return 0 }
        let url = baseURL.appendingPathComponent("api/v2/events/batch")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let payload: [String: Any] = ["events": events]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return 0 }
        req.httpBody = body
        do {
            let (data, resp) = try await session.data(for: req)
            guard let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            else { return 0 }
            return obj["created"] as? Int ?? 0
        } catch {
            return 0
        }
    }

    static func sha256Prefix(_ text: String, length: Int = 20) -> String {
        let digest = SHA256.hash(data: Data(text.utf8))
        let hex = digest.map { String(format: "%02x", $0) }.joined()
        return String(hex.prefix(length))
    }

    static func defaultDeviceID() -> String {
        Host.current().localizedName ?? ProcessInfo.processInfo.hostName.split(separator: ".").first.map(String.init) ?? "mac-local"
    }
}
