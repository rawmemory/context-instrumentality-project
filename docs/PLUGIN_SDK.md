# Raw Memory 社区连接器插件协议 v1（使用指南 & 开发上传手册）

Raw Memory 采用与 **Magpie / Raycast / Obsidian** 相同的**「中立内核 + 社区连接器生态」**分层架构：

- **主产品保持 100% 平台中立**：`Raw Memory.app`、核心引擎与默认 UI 仅内置通用个人上下文基础能力（AI 对话、浏览器、剪贴板、窗口焦点、语音、加密私密库），**不内置任何第三方 IM 或社交平台的专属适配代码、Bundle ID、商标或默认第三方目录 URL**。
- **社区连接器独立仓库、独立进程、独立权限**：所有针对特定第三方软件的接入都由社区或个人以独立代码仓维护，打包为 `.rmplugin`（Zip 归档）发布在作者自己的仓库中，由用户按需在本地安装，并通过开放本地 HTTP 总线 `POST http://127.0.0.1:8765/api/v2/events/batch` 写入统一事件。
- **默认最严格隐私边界**：社区连接器写入的数据默认标记为 `local_only`（仅本机可见，不暴露给 MCP Agent），用户必须在界面内显式选择放行特定会话/来源后，Agent 才能读取。

---

## 一、插件使用方法（用户侧）

打开 Raw Memory 桌面端或浏览器访问 `http://127.0.0.1:8765/`，在左侧栏点击 **「连接器」** 进入管理中心。

### 方式 A：导入本地 `.rmplugin` / `.zip` 插件包（推荐）

1. 从社区插件作者的 GitHub Releases 下载 `*.rmplugin`（或 `.zip`）文件，并可核对作者发布的 `SHA-256` 校验值。
2. 在 **「连接器 → 安装插件（使用方法）」** 页面，将 `.rmplugin` 文件拖入上传框或点击选择文件。
3. 内核会自动执行 **Zip-Slip 路径安全检查 + `manifest.json` Schema 强校验**，校验通过后解压至：
   ```text
   ~/.local/share/context-hub-v2/plugins/<plugin_id>/
   ```
4. 安装成功后，该连接器会立刻出现在左侧栏 **「社区连接器」** 分组中。

### 方式 B：通过 URL / Git 仓库 / 本机目录安装

在 **「连接器 → 安装插件（使用方法）」** 的链接输入框中粘贴以下任意一种地址，点击 **「安装」**：

- 直链下载包：`https://github.com/<author>/<plugin-repo>/releases/download/v0.4.0/<id>-v0.4.0.rmplugin`
- Git 仓库地址：`https://github.com/<author>/<plugin-repo>.git`（自动 `git clone --depth 1`）
- 本机开发目录：`/Users/<you>/path/to/my-connector-plugin`（适合本地自测）

> 等价 HTTP API：
> ```bash
> curl -X POST http://127.0.0.1:8765/api/plugins/install/url \
>   -H "Content-Type: application/json" \
>   -d '{"url": "/path/to/my-plugin-v0.1.0.rmplugin"}'
> ```

### 方式 C：订阅第三方社区插件目录（Registry）

Raw Memory 主程序**不预置**任何第三方社区目录。如果你想浏览社区维护的插件清单（Magpie 模式）：

1. 在 **「连接器 → 安装插件 → 社区插件目录」** 粘贴第三方社区维护的 `registry.json` URL（或本地 JSON 路径）并点击 **「订阅目录」**。
2. 订阅后即可在目录列表中查看各插件的版本、作者、免责声明与 SHA-256，并一键安装。
3. 可随时取消订阅，已安装插件不受影响。

### 日常管理：启停守护进程、独立授权、隐私放行与卸载

- **启停独立进程**：若插件包含本地采集守护进程（`daemon`），在 **「已安装」** 卡片或该连接器工作区顶部点击 **「启动 / 停止进程」**；Raw Memory 会以独立子进程启动它，并把运行日志持久化到 `~/.local/share/context-hub-v2/logs/plugin-<id>.log`。
- **macOS 独立系统权限**：如果某个社区插件需要「录屏」或「辅助功能」权限，请在 macOS 系统设置中**仅授权该插件自身的二进制程序**（位于 `~/.local/share/context-hub-v2/plugins/<id>/bin/...`），主程序 `Raw Memory.app` 无需也不申请录屏权限。
- **插件参数配置**：点击连接器右上角 **「设置」**，界面会根据该插件 `manifest.json` 里的 `settings_schema` 自动渲染配置表单并写入该插件的 `config_file`。
- **隐私边界放行**：社区连接器写入的数据默认全部为 `local_only`（对 Agent 不可见）。只有在连接器工作区中把特定会话/来源切换为 `shareable`（放行给 Agent）或 `redacted`（脱敏放行）后，MCP 才会向你的 AI Agent 暴露对应内容。
- **停用与彻底卸载**：在 **「连接器 → 已安装」** 中点击 **「停用」**（保留文件并停止后台进程）或 **「卸载」**（停止进程并删除插件目录；已沉淀到 `hub.sqlite3` 的个人历史数据默认保留，不会误删）。

---

## 二、插件开发与上传发布方法（作者侧）

任何人都可以用 Python、Swift、Node.js、Go 或 Rust 开发一个社区连接器插件，只需遵循 **Connector Plugin Protocol v1**。

### 1. 插件目录结构

```text
rawmemory-connector-example/
├── manifest.json          # 必填：插件元数据、界面视图、动态表单、守护进程与动作声明
├── README.md              # 推荐：安装说明、权限说明与独立免责声明
├── bin/                   # 可选：原生编译二进制（打包与安装时自动保留 +x 执行权限）
│   └── example-helper
└── scripts/               # 可选：Python / Shell 等同步或辅助脚本
    └── sync.py
```

### 2. `manifest.json` 完整规范（Schema v1）

```json
{
  "schema_version": 1,
  "id": "rawmemory-connector-example",
  "name": "Example Connector",
  "version": "0.1.0",
  "author": "Community Author",
  "license": "MIT",
  "homepage": "https://github.com/<you>/rawmemory-connector-example",
  "repository": "https://github.com/<you>/rawmemory-connector-example",
  "description": "社区维护的连接器，将本地数据通过开放总线写入 Raw Memory。",
  "disclaimer": "本插件为社区独立维护的非官方连接器，与原平台及 Raw Memory 主项目无官方关联。",
  "source_namespace": "im.example",
  "icon": "chat",
  "default_privacy": "local_only",
  "ui_views": ["im_threads", "social_feed", "article_reader"],
  "surface_labels": {
    "im_threads": "聊天会话",
    "social_feed": "动态信息流",
    "article_reader": "长文阅读"
  },
  "capabilities": ["paste_import", "archive_import"],
  "platforms": ["darwin", "linux", "win32"],
  "config_file": "plugins/rawmemory-connector-example/config.json",
  "settings_schema": [
    {
      "key": "enabled",
      "type": "boolean",
      "label": "启用自动采集",
      "description": "默认写入 local_only，仅本机可见",
      "default": true,
      "group": "采集设置"
    },
    {
      "key": "watch_keywords",
      "type": "string_list",
      "label": "关键词白名单",
      "description": "每行一项，仅采集匹配内容",
      "default": [],
      "group": "隐私门控"
    }
  ],
  "daemon": {
    "command": ["bin/example-helper"],
    "args": [
      "--endpoint", "{workbench_url}/api/v2/events/batch",
      "--config", "{config_path}",
      "--data-dir", "{data_dir}"
    ],
    "permissions_hint": "如需系统权限，请仅授予本插件独立二进制程序。",
    "auto_start": false
  },
  "actions": [
    {
      "id": "sync_once",
      "label": "立即增量同步",
      "description": "执行一次本地归档导入或增量拉取",
      "command": ["python3", "scripts/sync.py"],
      "args": ["--data-dir", "{data_dir}", "--endpoint", "{workbench_url}/api/v2/events/batch"]
    }
  ]
}
```

**字段要点说明**：

- `id`：全小写字母/数字/`.`/`-`/`_`，2–64 字符，全球唯一。
- `source_namespace`：写入 `raw_events.source` 的命名空间（如 `im.example`、`notes.notion`、`rss.feed`），匹配 `^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$`。
- `icon`：可选 `chat` | `rss` | `globe` | `mail` | `calendar` | `doc` | `plug`。
- `ui_views`：控制通用插件工作区自动渲染哪些视图标签，支持任意组合：
  - `im_threads`：左右双栏会话列表 + 气泡流 + 单会话隐私放行开关（读取 `context.session_id` / `context.session_name`）
  - `social_feed`：动态流卡片视图（匹配 `kind == "social_post"`）
  - `article_reader`：长文阅读视图（匹配 `kind == "article"`）
  - `other_feeds`：其他子面视图（收藏、小程序、视频号等非会话非文章内容）
  - `raw_stream`：通用时间流卡片
- `settings_schema` 支持字段类型：`boolean` | `string` | `text` | `string_list` | `select`。
- `daemon.args` 与 `actions[].args` 支持 4 个运行时变量插值（同时也会作为环境变量 `RAWMEMORY_PLUGIN_DIR`、`RAWMEMORY_DATA_DIR`、`RAWMEMORY_CONFIG_PATH`、`RAWMEMORY_WORKBENCH_URL` 注入进程）：
  - `{plugin_dir}`：当前插件安装目录绝对路径
  - `{data_dir}`：Raw Memory 数据目录（默认 `~/.local/share/context-hub-v2`）
  - `{config_path}`：该插件的配置文件绝对路径
  - `{workbench_url}`：本地 Workbench 地址（默认 `http://127.0.0.1:8765`）

### 3. 写入数据协议：`POST /api/v2/events/batch`

插件进程只需向本地总线发起标准 HTTP POST 即可将事件写入 Raw Memory（内置基于 `(source, provenance.source_id)` 的幂等去重）：

```json
{
  "events": [
    {
      "source": "im.example",
      "kind": "message",
      "t_start": 1795945000000,
      "actor": "Alice",
      "content": {
        "title": "项目群",
        "text": "周三下午三点对齐方案 B 细节。"
      },
      "context": {
        "session_id": "room_42",
        "session_name": "项目群",
        "surface": "chat",
        "sender": "Alice",
        "is_self": false
      },
      "provenance": {
        "connector": "rawmemory-connector-example",
        "source_id": "msg_room42_99182"
      },
      "privacy": {
        "tier": "local_only"
      }
    }
  ]
}
```

> 推荐 `kind` 约定：`message`（聊天消息）、`social_post`（动态流）、`article`（长文/公众号）、`favorite`（收藏）、`note`（笔记）。

### 4. 一键生成脚手架、校验与打包（`.rmplugin`）

无需手写样板文件，可以直接在 Raw Memory 客户端里完成全流程：

1. 打开 **「连接器 → 开发与上传插件」**。
2. **生成插件脚手架**：填写插件 ID、显示名、命名空间、作者与目标目录，点击 **「生成模板」**，自动产出 `manifest.json`、`scripts/sync.py` 与 `README.md`（等价 API：`POST /api/plugins/scaffold`）。
3. **开发并本地安装联调**：写完逻辑后，在「安装插件」里直接输入该本地目录路径安装调试，查看实时日志与 UI 渲染效果。
4. **校验与打包 `.rmplugin`**：在 **「校验与打包」** 输入插件目录路径，点击 **「校验清单」**（`POST /api/plugins/validate`）确认 0 Error，然后点击 **「打包 .rmplugin」**（`POST /api/plugins/pack`）。
5. 打包完成后会自动在 `<plugin_dir>/dist/` 下生成两份发布产物：
   - `<plugin_id>-v<version>.rmplugin`（可直接发给任何人拖拽安装的插件包）
   - `registry-entry.json`（含自动计算的 `sha256`、`download_url` 与元数据，用于提交社区目录 PR）

### 5. 上传与发布到社区市场（Magpie 模式）

为了让其他用户既能直接下载，又能通过社区目录一键订阅，按以下 4 步发布：

1. **创建独立 GitHub 仓库**（建议与 Raw Memory 主仓完全独立，例如 `https://github.com/<your-handle>/<plugin-id>`），并在 `README.md` 与 `manifest.json` 中写明社区免责声明和开源协议。
2. **发布 GitHub Release 并上传 `.rmplugin`**：
   ```bash
   gh release create v0.1.0 dist/<plugin_id>-v0.1.0.rmplugin \
     --title "v0.1.0" \
     --notes "SHA-256: <打包输出的 sha256>"
   ```
   > 用户现在已经可以通过「安装插件 → 粘贴 Release `.rmplugin` 链接」直接安装你的插件。
3. **提交 PR 到社区插件目录（Registry）**：
   - 将打包生成的 `dist/registry-entry.json` 追加到社区维护的目录仓库（格式参考 [`docs/community-registry-template.json`](community-registry-template.json)）的 `plugins` 数组中，并发起 Pull Request。
   - 社区维护者核对 `sha256`、合规声明与基础安全项后合并 PR。
4. **用户端自动可见**：所有订阅了该社区 `registry.json` 的 Raw Memory 用户，刷新目录后即可看到你的插件并一键安装更新。

---

## 三、完整插件管理 HTTP API 速查

| 端点 | 方法 | 用途 |
| :--- | :---: | :--- |
| `/api/plugins` | `GET` | 列出已安装插件、启用状态、守护进程状态、事件统计与已订阅目录 |
| `/api/plugins/install/upload` | `POST` | 上传 `.rmplugin` / `.zip`（支持 `multipart/form-data` 或 JSON `content_b64`） |
| `/api/plugins/install/url` | `POST` | 从 HTTPS `.rmplugin` 链接、Git URL 或本地目录/文件安装 |
| `/api/plugins/{id}/enable` | `POST` | 启用或停用插件（停用自动终止其守护进程） |
| `/api/plugins/{id}` | `DELETE` | 卸载插件（停止进程并清理插件目录） |
| `/api/plugins/{id}/config` | `GET` / `POST` | 读取或保存插件动态配置（匹配 `settings_schema`） |
| `/api/plugins/{id}/daemon/start` | `POST` | 启动插件独立后台守护进程 |
| `/api/plugins/{id}/daemon/stop` | `POST` | 停止插件独立后台守护进程 |
| `/api/plugins/{id}/action/{action_id}` | `POST` | 执行插件声明的自定义动作（如权限引导、手动同步） |
| `/api/plugins/scaffold` | `POST` | 生成标准插件项目脚手架 |
| `/api/plugins/validate` | `POST` | 校验插件目录与 `manifest.json` 规范 |
| `/api/plugins/pack` | `POST` | 打包 `.rmplugin`、计算 SHA-256 并生成 `registry-entry.json` |
| `/api/plugins/registries` | `GET` / `POST` / `DELETE` | 查询、订阅或取消订阅社区 `registry.json` 目录 |
| `/api/plugins/registries/catalog` | `GET` | 拉取指定社区目录的在线插件清单 |
