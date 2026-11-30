# Raw Memory Desktop (`native/RawMemoryApp`)

轻量原生 macOS 菜单栏客户端（`app.rawmemory.desktop`，SwiftUI + macOS 14+），采用 **「中立核心壳 + 开放社区连接器插件生态」** 架构：

- **中立核心，风险物理隔离**：主应用 `Raw Memory.app` 仅内置与平台无关的基础原生能力（窗口焦点停留、本地 Workbench 嵌入式窗口、隐私暂停、`SMAppService` 登录自启），**不包含任何第三方 IM / 社交软件的专属适配代码、Bundle ID 或录屏逻辑**。
- **事件驱动 Focus for Agent**：基于 `NSWorkspace.didActivateApplicationNotification` 事件驱动，切窗 0ms 响应，自动拦截密码管理器与无痕窗口，5 分钟长停留定时切片并直推 `http://127.0.0.1:8765/api/v2/events/batch`。
- **社区连接器独立托管**：任何第三方应用连接器（`.rmplugin`）均在用户本机 `~/.local/share/context-hub-v2/plugins/<plugin-id>/` 下以独立进程与独立权限运行，通过开放 HTTP 总线写入事件，可在应用内「连接器」工作台一键安装、启停、配置或卸载。
- **菜单栏控制与内嵌工作台**：内置 `WKWebView` 展示本地 Workbench (`http://127.0.0.1:8765/`)、15/30/60 分钟「隐私暂停」、一键跳转「连接器」与「接入 Agent」。

## 构建、签名与打包 `.dmg`

```bash
# 构建并签名 Raw Memory.app（自动选择本机 Apple Development 证书，无证书则回退 ad-hoc）
bash native/RawMemoryApp/scripts/build_app.sh --dmg

# 安装到 /Applications 并启动
rm -rf "/Applications/Raw Memory.app"
cp -R "dist/deliverables/macos-app/Raw Memory.app" "/Applications/Raw Memory.app"
open "/Applications/Raw Memory.app"
```
