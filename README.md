# codex-orchestrator

> 让 **Antigravity / Gemini**（或其他主控 Agent）稳定调度本地 **OpenAI Codex CLI / Codex App**：**零轮询自动接收结果 + 可配置定时巡检监控 + 独立代码审查闭环 + `codex://threads/...` 秒读会话**。

[English README](./README_EN.md) | [日常 Prompt 示例](./prompts/dispatch-examples.md) | [通用 System Prompt（非 Skill 环境）](./prompts/standalone-system-prompt.md)

---

## 为什么做这个项目？

网上常见一种「让两个 AI 现场互写 socket/FIFO 通讯脚本 + 用 `codex queue` 指挥 Codex Desktop」的做法，演示很酷，但日常用很容易翻车：
1. **依赖 LLM 自觉回调**：Codex 一旦上下文压缩忘调回调、遇到报错中止或卡审批弹窗，主控 Agent 就会永久挂死干等；
2. **`codex queue --resume` 静默警告**：唤醒失败只打 warning 但退出码仍是 0；
3. **临时通讯脚本易竞态**：先发后听丢消息、沙箱拦截本地端口/跨目录 IPC、协议每次漂移；
4. **缺少看门狗和轮次上限**：卡死无人知晓，或两模型互相挑刺无限烧额度。

**`codex-orchestrator`** 把这套协作沉淀成一个 **零第三方依赖（仅 Python 标准库）的本地调度器 + 标准 Agent Skill + 开箱即用 Prompt 模板**，彻底解决上述问题：

- **零轮询、事件驱动**：主控 Agent 后台挂起脚本，进程结束即自动唤醒，不写 `sleep` 死循环；
- **双引擎支持（稳定性 vs App 实时可见兼得）**：
  - `exec-run`（默认最稳）：封装 `codex exec` / `codex exec resume`，确定性退出码、`--worktree` 隔离、`--output-schema` 严格结构化输出；
  - `queue-run`（Codex App + CLI 双端实时可见）：封装 `codex queue` + 严格 warning 校验，并用 macOS 原生 **`kqueue`** 监听 Codex 底层 rollout `.jsonl` 直到系统写入 `task_complete` —— **完全不靠 Codex 记住去调任何回调脚本！**
- **可配置周期巡检（Watchdog）**：默认每 **20 分钟**体检一次（支持用户任意设为 `10m`/`15m`/`30m`，汇报风格支持“每次简报”或“正常静默、异常/完成才报”），综合判断事件活性、报错循环与 `git diff` 产出；
- **`codex://threads/<uuid>` 秒读上下文**：直接把 Codex App 复制的线程链接贴给主控 Agent，1 秒提取摘要、近期对话和当前运行状态，无缝接力；
- **内置零依赖轻量可视化看板（`dashboard`）**：纯 Python 标准库 + 单页前端，只监听 `127.0.0.1`，点进去就能像聊天软件一样实时看每个 `exec-run` / `queue-run` 子进程的对话输出、折叠思考、工具命令、多轮切换与 `git diff`（同时支持浏览全部本地 Codex 会话）；
- **交接省 Token + 零临时文件残留**：支持 `--delete-prompt-file` 发送后秒删临时 prompt 文件（且默认不再在运行目录留下散落的 `prompt_r*.md`）、`read-thread --final-only` 只取每轮最终结论、`inspect` 精简 3 行巡检输出、以及 `cleanup --keep-days 7` 定期清理；
- **不污染目标仓库**：运行日志统一存放在 `~/.gemini/antigravity/codex-runs/<task_id>/`（可用 `CODEX_ORCH_STATE_DIR` 自定义）。

---

## 工作流架构

```mermaid
flowchart TD
    U["用户下达任务 + 可选巡检间隔 / 汇报风格 (默认 20m)"] --> D["1. 派活 Dispatch<br/>exec-run (默认最稳) 或 queue-run (App+CLI 实时可见)<br/>后台运行 + 挂载 Watchdog 定时器"]
    D --> W["2. 零轮询后台运行"]
    W -->|"每隔 N 分钟定时唤醒"| M["3. 周期巡检 Inspect<br/>检查事件流活性 + 错误数 + git diff --stat<br/>评级: HEALTHY / LONG_RUNNING / STUCK / LOOPING"]
    M -->|"健康推进"| M1["按汇报风格简报或静默 + 续挂定时器"] --> W
    M -->|"疑似卡死 / 死循环"| M2["报告证据交用户决定 (或授权后自动纠偏重试 1 次)"]
    W -->|"任务完成 (事件自动唤醒)"| R["4. 自动接收 & 独立验收 Review<br/>取消剩余定时器 + 读 last_msg + 独立审 git diff / 复跑测试"]
    R -->|"通过"| Done["5. 交付验收报告 + codex resume 接管命令"]
    R -->|"需修改 且 round < max_rounds"| Rework["生成精准修改单 → resume 下一轮"] --> W
    R -->|"达上限或需求歧义"| Escalate["停止自动循环，交用户拍板"]
```

---

## 两种执行模式对比

| 特性 | `exec-run`（默认，最稳） | `queue-run`（App + CLI 实时可见） |
| --- | --- | --- |
| 底层机制 | `codex exec` / `codex exec resume` | `codex queue` + `kqueue` 监听 rollout `.jsonl` |
| 前置条件 | 无需打开 Codex App，开箱即用 | 需在 Codex App / CLI 有一个已有线程（或用 `list-threads` 选取） |
| Codex CLI 可见性 | 支持 `codex resume <id>` / `--include-non-interactive` | 实时可见（`codex agents` / `codex resume`） |
| Codex App 侧边栏实时可见 | 否（`source=exec` 不走共享 daemon） | **是**（原生 `vscode`/`cli` 线程实时滚动） |
| `--worktree` / `--schema` | 原生支持 | 沿用目标线程配置 |
| 零轮询 / 不靠 LLM 回调 | **是**（进程退出即唤醒） | **是**（监听系统级 `task_complete` 事件） |

---

## 30 秒快速安装

### 环境要求
- macOS 或 Linux（macOS 原生使用 `kqueue` 零忙等；Linux 自动回退轻量监听）
- Python >= 3.9（零第三方依赖）
- 本地已安装并登录 [OpenAI Codex CLI](https://github.com/openai/codex)（`codex --version` 可用；`queue-run` 需要支持 `codex queue` 的版本）

### 一键安装

```bash
git clone <your-repo-url> codex-orchestrator
cd codex-orchestrator

# 1) 全局安装到 Antigravity（推荐，所有项目通用）
./install.sh --global

# 2) 或仅安装到单个项目（随仓库共享给团队）
./install.sh --workspace /path/to/your-project

# 3) 如果你的朋友用 Claude Code，也可以装到 Claude 全局 Skill
./install.sh --claude

# 开发者软链模式 / 卸载
./install.sh --global --symlink
./install.sh --global --uninstall
```

> 安装后，新开一个 Antigravity 对话窗口即可自动发现 `codex-orchestrator` Skill。如果你使用的工具不支持 Skill，直接复制 [prompts/standalone-system-prompt.md](./prompts/standalone-system-prompt.md) 到你的系统提示词即可。

---

## 快速使用

### 1. 自然语言直接用（推荐）
直接把下面任意一句话发给 Antigravity（更多例子见 [prompts/dispatch-examples.md](./prompts/dispatch-examples.md)）：

- **默认最稳派活（20 分钟汇报一次）**：
  > 把 `/path/to/repo` 的某某模块重构派给 Codex 做，要求补齐单测并跑通 `pytest`，做完你帮我 review diff。
- **Codex App 实时可见 + 自定义监控**：
  > 用 `queue` 模式把任务派到 `codex://threads/<uuid>`，每 10 分钟盯一次，正常时静默、出问题或做完再报我。
- **秒读 Codex 会话记录**：
  > 快速读取 `codex://threads/<uuid>`，总结做到哪一步了以及当前是否在跑。

### 2. 直接命令行调用脚本

```bash
SCRIPT="$HOME/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py"

# 列出当前仓库最近活跃的 Codex App / CLI 线程（只读）
python3 "$SCRIPT" list-threads --cwd /path/to/repo

# 秒读任意线程（支持裸 UUID、会话名或 codex://threads/... 链接）
python3 "$SCRIPT" read-thread "codex://threads/<uuid>" --last-messages 12 --include-tools

# 用 exec 模式执行任务
python3 "$SCRIPT" exec-run --repo /path/to/repo --prompt "修复 parser 边界条件并运行 pytest"

# 用 queue 模式投递到已有 App/CLI 线程并事件等待完成
python3 "$SCRIPT" queue-run --thread-id "codex://threads/<uuid>" --prompt "补充回归测试"

# 巡检运行中或已完成的任务健康状态
python3 "$SCRIPT" inspect --task-id <task_id>

# 启动轻量本地可视化看板（浏览器实时看每个子进程聊天输出与 diff）
python3 "$SCRIPT" dashboard --open

# 查看历史调度记录
python3 "$SCRIPT" list-runs
```

---

## 仓库结构

```text
codex-orchestrator/
├── README.md                          # 中文主文档
├── README_EN.md                       # English documentation
├── LICENSE                            # MIT License
├── install.sh                         # 一键安装 / 卸载脚本（Antigravity / Workspace / Claude）
├── skill/
│   └── codex-orchestrator/
│       ├── SKILL.md                   # Agent Skill 规范与编排协议
│       ├── scripts/
│       │   ├── codex_orchestrator.py  # 零依赖统一调度与监控脚本
│       │   └── dashboard.py           # 零依赖本地可视化看板服务 (127.0.0.1)
│       └── resources/
│           ├── dashboard.html         # 单页现代 UI（暗/亮主题、聊天流、命令与 Diff）
│           └── result_schema.json     # 可选严格结构化输出 JSON Schema
├── prompts/
│   ├── dispatch-examples.md           # 中英文日常派活 / 监控 / 速读 Prompt 模板
│   ├── task-brief-template.md         # 派给 Codex 的结构化任务单模板
│   └── standalone-system-prompt.md    # 非 Skill 环境的独立 System Prompt
└── tests/
    └── test_orchestrator.py           # 本地零网单测套件
```

---

## 环境变量与自定义

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CODEX_ORCH_STATE_DIR` | `~/.gemini/antigravity/codex-runs` | 调度状态与日志根目录 |
| `CODEX_HOME` | `~/.codex` | Codex 配置与本地会话目录 |
| `CODEX_BIN` | `codex` | 自定义 `codex` 可执行文件路径 |

---

## 运行自测（无需调用任何 API）

```bash
python3 -m unittest discover -s tests -v
```

---

## 常见问题（FAQ）

**Q：脚本会修改 `~/.codex/state_*.sqlite` 吗？安全吗？**
不会。脚本始终以 **只读模式**（`file:...?mode=ro`）查询本地 SQLite 状态库，只读读取 rollout `.jsonl`，所有调度状态都写在独立的 `CODEX_ORCH_STATE_DIR` 中。

**Q：`queue-run` 提示 `codex queue failed or produced a resume warning` 怎么办？**
说明 Codex App 或本地 `codex app-server daemon` 当前未运行，或目标线程未加载。打开 Codex Desktop App（或启动 `codex app-server daemon start`），或者直接切回无需前置条件的 `exec-run` 模式。

**Q：如何防止两个 AI 互相挑刺无限循环？**
内置默认 `max_rounds = 3` 硬上限；超过轮次或发现需求歧义时自动停止并交由人工拍板。

---

## License

[MIT](./LICENSE)
