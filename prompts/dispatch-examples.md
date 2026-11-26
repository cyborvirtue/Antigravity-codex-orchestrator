# 日常派活与接管 Prompt 示例（可直接复制使用）

安装好 `codex-orchestrator` Skill 后，你不需要记脚本参数，直接用自然语言跟 Antigravity / Gemini 对话即可。

---

## 1. 默认模式派活（最稳 `exec` 模式，默认 20 分钟巡检汇报）

> 把 `/path/to/my-repo` 里的认证中间件重构派给 Codex 做。要求保持对外 API 兼容、补全单元测试并通过 `pytest`。做完后你帮我 review diff 再交付。

---

## 2. 自定义监控间隔 + 汇报风格

### 每 10 分钟汇报一次简报
> 把 `/path/to/my-repo` 的导出模块性能优化派给 Codex，每 10 分钟盯一次并给我发简短进度，最多自动返工 3 轮。

### 正常时保持静默，异常或完成才提醒
> 把 `/path/to/my-repo` 的数据清洗脚本派给 Codex 写，每 15 分钟巡检一次，但正常推进时保持静默，只有卡死、报错循环或做完验收时再通知我。

### 允许疑似卡死时自动纠偏重启 1 次
> 把这个重构任务派给 Codex（开 `--worktree` 隔离改动），每 20 分钟监控一次；如果判定卡死或报错死循环，允许你自动终止并带纠偏提示 resume 重试 1 次，还不行再找我。

---

## 3. Codex App + CLI 双端实时可见模式（`queue` 模式）

先在 Codex Desktop App 或 Codex CLI 里新建/打开一个会话，复制它的线程链接（`codex://threads/<uuid>`）或直接让 Agent 列出来让你选：

### 方式 A：直接贴 `codex://threads/...` 链接
> 用 `queue` 模式把下面的任务派到这条 Codex 会话里，这样我能在 Codex App 里实时看到过程：
> `codex://threads/019xxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
>
> 任务：完成 `src/parser.py` 的边界条件修复并补齐测试。每 15 分钟巡检一次，做完后自动接收并帮我 review。

### 方式 B：让 Agent 自动列出当前仓库最近的 App/CLI 线程
> 先帮我列出 `/path/to/my-repo` 最近活跃的 Codex App/CLI 线程，我挑一个后用 `queue` 模式派活。

---

## 4. 秒读已有 Codex 会话并接力（Context Handoff）

> 快速读取一下这条 Codex 会话记录，帮我总结它做到哪一步、当前是空闲还是在跑，以及下一步该怎么推进：
> `codex://threads/019xxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

---

## 5. English Examples

### Reliable default (`exec` mode, 20m watchdog)
> Dispatch the caching refactor in `/path/to/my-repo` to Codex. Keep public interfaces unchanged, add unit tests, and run `pytest`. Review the diff independently before reporting back.

### App + CLI live-visible (`queue` mode) with custom interval
> Use `queue` mode to send this task to `codex://threads/<uuid>`: fix issue #42 and add regression tests. Monitor every 10 minutes silently (`only-on-issue`), auto-receive on completion, and run up to 2 review-rework rounds.

### Instant thread inspection
> Read `codex://threads/<uuid>` and summarize the last 10 messages, current turn status, and any open blockers.
