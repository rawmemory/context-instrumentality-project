# Read for Agent · 浏览器通道

双轨采集架构，同时覆盖“零配置多浏览器无锁同步”与“深度正文/划词/侧边栏增强”：

1. **本地多浏览器无锁采集器**（[`packages/collectors/src/context_collectors/browser.py`](../../packages/collectors/src/context_collectors/browser.py)）：
   - 自动发现 Chrome / Arc / **Ego Lite** / Brave / Edge / Dia / Comet / Vivaldi / Opera / Safari / **Firefox / Zen** 历史与书签库（支持 `CONTEXT_BROWSER_PATHS` 扩展自定义路径）。
   - WAL 感知增量快照只读查询 + 分页追赶机制（不锁死运行中的浏览器，也不再漏掉 `-wal` 中的实时访问或卡在旧水位）。
   - 过滤 OAuth/登录/子帧跳板噪声，自动抽取**搜索意图**（`kind="search_query"`）、同步**书签**（`kind="bookmark"`）、合并 2 分钟内重复访问，并支持用户自定义屏蔽域/仅本机域（`browser_config.json`）。
   - 命令：`uv run raw-collectors sync --collector browser --since-days 7`
2. **Chrome / Arc / Ego Lite MV3 深度阅读扩展**（[`extensions/browser/`](../../extensions/browser/README.md)）：
   - 三层有效停留门禁（含无痕模式绝对防火墙 + Service Worker 休眠后实时状态恢复）+ Defuddle / Readability 正文转 Markdown。
   - **L0 追加式划词与收藏**：首次停留入库后，后续划词/复制发射独立 `kind="excerpt"` 事件，主动收藏支持附加批注（`kind="page_pin"`），绝不因去重丢数据。
   - URL 规范化与服务端 `anchors.py` 完全一致，支持 SPA 路由切换实时刷新 Promnesia 关联侧边栏，并同时直连 Hub (`:8741`) 与 Workbench (`:8765`)。
