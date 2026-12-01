import AppKit
import SwiftUI
import WebKit

/// Transparent native AppKit drag strip occupying the hidden-titlebar top band (right of macOS traffic lights).
/// Guarantees native window dragging, Sequoia window tiling, and double-click zoom even while WebView loads or is offline.
private final class TitlebarDragNSView: NSView {
    override var mouseDownCanMoveWindow: Bool { true }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        guard let win = window else { return }
        win.isMovable = true
        win.isMovableByWindowBackground = true
        win.titlebarAppearsTransparent = true
    }

    override func mouseDown(with event: NSEvent) {
        guard let win = window else {
            super.mouseDown(with: event)
            return
        }
        if event.clickCount == 2 {
            win.performZoom(nil)
        } else {
            win.performDrag(with: event)
        }
    }
}

private struct NativeTitlebarDragStrip: NSViewRepresentable {
    func makeNSView(context: Context) -> TitlebarDragNSView {
        let view = TitlebarDragNSView(frame: .zero)
        view.wantsLayer = true
        view.layer?.backgroundColor = NSColor.clear.cgColor
        return view
    }

    func updateNSView(_ nsView: TitlebarDragNSView, context: Context) {}
}

struct WorkbenchWebViewRepresentable: NSViewRepresentable {
    let url: URL
    let reloadToken: Int

    func makeCoordinator() -> Coordinator {
        Coordinator()
    }

    func makeNSView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.preferences.setValue(true, forKey: "developerExtrasEnabled")
        cfg.userContentController.add(context.coordinator, name: "windowDrag")
        let webView = WKWebView(frame: .zero, configuration: cfg)
        webView.uiDelegate = context.coordinator
        webView.navigationDelegate = context.coordinator
        context.coordinator.webView = webView
        context.coordinator.lastReloadToken = reloadToken
        webView.load(URLRequest(url: url))
        return webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {
        if context.coordinator.lastReloadToken != reloadToken {
            context.coordinator.lastReloadToken = reloadToken
            if webView.url != nil {
                webView.reload()
            } else {
                webView.load(URLRequest(url: url))
            }
        }
    }

    static func dismantleNSView(_ webView: WKWebView, coordinator: Coordinator) {
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "windowDrag")
    }

    final class Coordinator: NSObject, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler {
        weak var webView: WKWebView?
        var lastReloadToken: Int = 0

        @MainActor
        func userContentController(
            _ userContentController: WKUserContentController,
            didReceive message: WKScriptMessage
        ) {
            guard message.name == "windowDrag", let win = webView?.window else { return }
            let action = (message.body as? String) ?? "drag"
            if action == "zoom" {
                win.performZoom(nil)
                return
            }
            if let event = NSApp.currentEvent {
                win.performDrag(with: event)
            }
        }

        func webView(
            _ webView: WKWebView,
            runOpenPanelWith parameters: WKOpenPanelParameters,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping ([URL]?) -> Void
        ) {
            let panel = NSOpenPanel()
            panel.canChooseFiles = true
            panel.canChooseDirectories = false
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            panel.begin { response in
                completionHandler(response == .OK ? panel.urls : nil)
            }
        }

        func webView(
            _ webView: WKWebView,
            runJavaScriptConfirmPanelWithMessage message: String,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping (Bool) -> Void
        ) {
            let alert = NSAlert()
            alert.messageText = "Raw Memory"
            alert.informativeText = message
            alert.addButton(withTitle: "确认")
            alert.addButton(withTitle: "取消")
            completionHandler(alert.runModal() == .alertFirstButtonReturn)
        }

        func webView(
            _ webView: WKWebView,
            createWebViewWith configuration: WKWebViewConfiguration,
            for navigationAction: WKNavigationAction,
            windowFeatures: WKWindowFeatures
        ) -> WKWebView? {
            if let target = navigationAction.request.url {
                NSWorkspace.shared.open(target)
            }
            return nil
        }
    }
}

struct WorkbenchWindowView: View {
    @ObservedObject var state: AppState
    @Environment(\.openWindow) private var openWindow
    @State private var reloadToken: Int = 0
    @State private var hasMountedWebView: Bool = false

    private var nativeURL: URL {
        URL(string: "http://127.0.0.1:\(state.engine.port)/?native=1") ?? state.engine.baseURL
    }

    var body: some View {
        ZStack(alignment: .top) {
            if state.engineOnline || hasMountedWebView {
                WorkbenchWebViewRepresentable(url: nativeURL, reloadToken: reloadToken)
                    .ignoresSafeArea()
                    .onAppear { hasMountedWebView = true }
            }

            if !state.engineOnline && !hasMountedWebView {
                VStack(spacing: 12) {
                    ProgressView()
                    Text(state.statusNote)
                        .font(.system(size: 13))
                        .foregroundStyle(.secondary)
                    Button("重试连接本地引擎") {
                        Task {
                            let ok = await state.engine.ensureRunning()
                            state.engineOnline = ok
                            if ok { reloadToken += 1 }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if !state.engineOnline && hasMountedWebView {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("本地引擎重连中…")
                        .font(.system(size: 12, weight: .medium))
                    Button("立即重连") {
                        Task {
                            let ok = await state.engine.ensureRunning()
                            state.engineOnline = ok
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .background(.ultraThinMaterial, in: Capsule())
                .padding(.top, 30)
            }

            // Always-draggable native AppKit top titlebar strip (leaves left 76pt clear for traffic lights)
            HStack(spacing: 0) {
                Color.clear
                    .frame(width: 76, height: 26)
                    .allowsHitTesting(false)
                NativeTitlebarDragStrip()
                    .frame(maxWidth: .infinity, maxHeight: 26)
            }
            .frame(height: 26)
            .ignoresSafeArea(edges: .top)
        }
        .frame(minWidth: 960, minHeight: 640)
        .onReceive(NotificationCenter.default.publisher(for: .rawMemoryReloadWorkbench)) { _ in
            reloadToken += 1
        }
        .onAppear {
            NSApp.setActivationPolicy(.regular)
            NSApp.activate(ignoringOtherApps: true)
            state.periodicRefresh()
        }
        .onDisappear {
            // Return to clean menu-bar accessory mode when no regular windows remain open
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                let hasVisible = NSApp.windows.contains { $0.isVisible && $0.level == .normal && !$0.title.isEmpty }
                if !hasVisible {
                    NSApp.setActivationPolicy(.accessory)
                }
            }
        }
    }
}
