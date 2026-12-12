# 历史记忆整理与恢复

整理从情景和用户最后一次反馈出发。按项目、日期分片后先在每个项目中合并重复规则，再检查跨项目的偏好、有效决策、用户画像和 Wiki。每次运行都有独立目录，默认保护人工记忆。标为失败的尝试可以保留过程记录，不能成为新的工作流、偏好、承诺或确认决策。

## 先看范围

```sh
raw-memory dream backfill --data-dir "$HUB" --mode rebuild --preserve-manual \
  --dry-run --aggregate-only
```

把 `HUB` 指向已有数据目录。预演以只读方式打开数据库，不调用模型。报告里的可整理情景数是初步估计，实际执行时会拆分混合隐私情景、整理项目名并筛掉环境噪声。使用 `--shadow-clone` 的预演仍会创建真实副本。不要把创建过的副本作为下一次新建目标。

## 运行独立副本

先确认本机磁盘有足够空间放置完整数据库、WAL、临时文件和索引。以下例子假设已经在首选项中配置了可信任的本机兼容模型。请为 `SHADOW` 选择新的、与原目录互不包含的私有路径。

```sh
raw-memory dream backfill --data-dir "$HUB" --shadow-clone "$SHADOW" \
  --mode rebuild --preserve-manual --runner openai_compat \
  --concurrency 1 --aggregate-only
```

- SQLite Online Backup 使用固定的只读快照。先在临时目录校验，再发布到新路径。目录权限为 0700，数据库权限为 0600。副本不含原始音频或外置正文文件。复测时应在同一副本上比较整理前后。
- 命令行工具安装在本机，也可能连接远端模型。默认排除仅本机资料。若显式启用 `--allow-local-only`，只接受回环地址的兼容接口，禁用代理、重定向和云端回退。还需自行确认回环服务确实使用本机推理。凭据通过环境变量或既有 ADC 获取，不写入输入文档。
- 日期过滤、`--max-shards` 与增量模式均保留范围外的记录。日期或分片受限时不替换全局画像与 Wiki。选择整库重建时仍会保护未提供给模型的记录、运行期间被修改的记忆和人工维护的内容。只有主动加上 `--no-preserve-manual` 才关闭人工记忆保护。
- 模型只能引用本次可见的证据。用 `keep_memory_ids` 或 `keep_profile_slugs` 保留原件，避免用摘要覆写完整内容。决策以证据时间校验，漏写的旧主题继续保留。批注须由模型在 `applied_annotation_ids` 中确认，期间再次修改的批注继续等待处理。

## 恢复中断任务

在副本的 `dream_runs` 内找到未完成的运行目录名，作为 `RUN_KEY`。保留原来使用的模式、模型与范围。

```sh
raw-memory dream backfill --data-dir "$HUB" --shadow-clone "$SHADOW" \
  --mode rebuild --preserve-manual --runner openai_compat \
  --concurrency 1 --resume "$RUN_KEY" --aggregate-only
```

恢复先核对副本身份和来源。新增事件留给下一轮。已存在的原始记录被撤权、编辑、到期时间改变或删除时，应新建副本。分片的输入、模型路由和输出摘要都匹配时，才会复用检查点。已提交的任务不能再次恢复。

项目清理、旧情景拆分与噪声分类发生在模型调用前。模型分片失败时不替换已有记忆。最终情景、决策、记忆和画像在一次数据库事务中提交。Markdown 和 Wiki 属于提交后的独立投影。校验失败或没有有效卡片时保留上一版 Wiki，检查报告中的 `lint_ok` 与 `published`。索引构建失败时应先核对数据库与 `committed.json`，避免重复提交。

## 验收

比较新旧记忆数、决策时间线、人工内容校验值、画像引用、索引行数和私人黄金集。在 `dream_runs/<RUN_KEY>` 中仅本机查看报告，目录可能含个人资料。分享时只使用 `--aggregate-only` 的计数结果。副本不会自动切换到当前运行的服务。若原库继续收集，请在正式切换前处理期间的新增、编辑和撤权记录。
