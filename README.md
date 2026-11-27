# Antigravity-codex-orchestrator

<p align="center">
  <strong>让 Antigravity / Gemini 稳定指挥本地 OpenAI Codex 的零轮询调度器 + 可视化看板 + Agent Skill</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9%2B%20(Zero%20Deps)-3776AB?logo=python&logoColor=white" alt="Python 3.9+ Zero Dependencies" />
  <img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Linux-111827" alt="macOS | Linux" />
  <img src="https://img.shields.io/badge/License-MIT-10B981" alt="MIT License" />
  <a href="./README_EN.md"><img src="https://img.shields.io/badge/Docs-English-6366F1" alt="English README" /></a>
</p>

**核心定位**：Gemini / Antigravity 负责 **架构拆解、看门狗巡检、独立代码审查与验收**，本地 Codex（GPT）负责 **一线写代码、跑测试、修 Bug**——两者通过 **零轮询事件驱动** 稳定接力，并附带一个 **零第三方依赖的轻量本地看板**，让你随时点开像聊天窗口一样看每个子进程的思维链、输出正文、折叠工具调用与 `git diff`。

> 快速导航：[为什么做它](#为什么做这个项目) · [核心能力](#核心能力一览) · [30 秒安装](#30-秒快速安装) · [日常用法](#日常怎么用) · [轻量看板](#轻量可视化看板) · [命令行速查](#命令行速查) · [English README](./README_EN.md)

---

## 为什么做这个项目？

网上流传过一种“让两个 AI 现场互写 socket/FIFO 通讯脚本 + 用 `codex queue` 指挥 Codex Desktop”的玩法，演示很炫，但日常干活容易翻车：

1. **回传全靠 LLM “自觉”**：Codex 一旦上下文变长忘调回调脚本、中途报错退出或卡审批弹窗，主控 Agent 就会永久挂死干等；
2. **`codex queue --resume` 静默警告**：唤醒失败只打 warning 但退出码依然是 `0`；
3. **临时通讯脚本脆弱**：容易触发先发后听竞态、沙箱禁网拦截、同任务并发写坏状态文件；
4. **子进程像黑盒**：用 `codex exec` 跑后台任务虽然稳，但不在 Codex App 侧边栏显示，不好实时看子进程在干嘛；
5. **交接废话烧 Token + 残留杂乱 Prompt 文件**。

**`Antigravity-codex-orchestrator`** 用纯 Python 标准库把整套协作工程化落地，开箱即用、零依赖、可复用。

---

## 核心能力一览

- **零轮询事件驱动自动接收**：后台启动任务，结束即自动唤醒主控 Agent 验收，不写 `sleep` 轮询循环。
- **双引擎调度（最稳后台 + App 已有线程续聊）**：
  - `exec-run`（默认主力）：封装 `codex exec` / `codex exec resume`（续跑严格透传 `--sandbox`），支持 `--worktree` 隔离、`--schema` 结构化输出、`fcntl.flock` 同任务并发防冲突。
  - `queue-run`（Codex App + CLI 实时可见）：投递到已有交互线程并校验 `--resume` 警告，通过 macOS 原生 **`kqueue`**（Linux 自动回退）监听 rollout `.jsonl` 直到**本轮对应 `turn_id`** 写入系统级 `task_complete`——完全不靠 Codex 记住调回调脚本。
- **可配置周期巡检（Watchdog）**：默认每 **20 分钟**体检一次（支持派活时任意设为 `10m`/`15m`/`30m`，支持“每次简报”或“正常静默、异常/完成才报”），按事件活性、连续报错与 `git diff` 输出 4 级健康评级。
- **轻量高颜值本地看板（`dashboard`）**：纯标准库监听 `127.0.0.1`，点进去直接看每个子进程的实时聊天流——**精确标注双方真实模型与推理档位**（如 `✦ Gemini 4 Neon · High → ◈ gpt-6.2-sol · xhigh`）、**思维链默认清晰展开**、**连续工具调用自动聚合收缩**、完整支持 Markdown 表格与 `Git Diff`、暗/亮主题切换。
- **`codex://threads/<uuid>` 一键秒读**：直接粘贴 Codex App 复制的线程链接，1 秒读取会话状态与近期对话（`--final-only` 过滤中间过程播报，省 70%+ 上下文）。
- **省 Token 交接 + 零临时文件残留**：支持 `--delete-prompt-file` 读完秒删临时文件，默认不生成散落的 `prompt_r*.md`，内置 `cleanup` 一键清理旧记录，绝不污染目标代码仓库的 `git status`。

---

## 工作流架构

```mermaid
flowchart TD
    U["用户一句话派活<br/>(可选巡检间隔 / 汇报风格，默认 20m)"] --> D["1. 派活 Dispatch<br/>exec-run (默认最稳) / queue-run (已有 App 线程)<br/>零临时文件残留 + 挂载 Watchdog 定时器"]
    D --> W["2. 零轮询后台运行<br/>(随时在本地看板 127.0.0.1 实时查看)"]
    W -->|"每隔 N 分钟定时唤醒"| M["3. 轻量巡检 Inspect<br/>3 行精简输出：事件活性 + 报错数 + git 改动<br/>HEALTHY / LONG_RUNNING / STUCK / LOOPING"]
    M -->|"健康推进"| M1["按偏好简报或静默 + 续挂定时器"] --> W
    M -->|"疑似卡死 / 死循环"| M2["汇报证据交用户决定<br/>(或授权后自动纠偏重试 1 次)"]
    W -->|"任务结束 (系统事件自动唤醒)"| R["4. 自动接收 & 独立验收 Review<br/>取消剩余定时器 + 独立审 git diff / 复跑测试"]
    R -->|"通过"| Done["5. 交付验收报告 + codex resume 接管命令"]
    R -->|"有缺陷 且 round < max_rounds"| Rework["仅发增量修改单 → resume 返工"] --> W
    R -->|"达上限或需求歧义"| Escalate["停止自动循环，交用户拍板"]
```

---

## 两种执行模式对比

| 维度 | `exec-run`（默认，推荐主力） | `queue-run`（已有 App/CLI 线程续聊） |
| --- | --- | --- |
| 底层机制 | `codex exec` / `codex exec resume` | `codex queue` + `kqueue` 监听 rollout `.jsonl` |
| 前置条件 | 无需打开 Codex App，零前置 | 需提供 Codex App / CLI 里已有的 `thread_id` 或 `codex://threads/...` |
| 可视化观看 | **内置本地看板实时看全过程** + `codex resume <id>` CLI 接管 | Codex App 侧边栏 + Codex CLI + 本地看板三端同步可见 |
| `--worktree` 隔离 / `--schema` | 原生支持 | 沿用目标线程环境 |
| 并发多任务 | 支持多任务独立并行 | 适合单线程接力续聊 |
| 零轮询 / 不靠 LLM 回调 | **是**（进程退出即唤醒） | **是**（校验 `turn_id` 后监听 `task_complete`） |

---

## 30 秒快速安装

### 环境要求
- macOS 或 Linux
- Python >= 3.9（**零第三方依赖**，纯标准库）
- 已安装并登录 [OpenAI Codex CLI](https://github.com/openai/codex)（`codex --version` 可用）

### 一键安装

```bash
git clone https://github.com/cyborvirtue/Antigravity-codex-orchestrator.git
cd Antigravity-codex-orchestrator

# 1) 全局安装到 Antigravity（推荐，本机所有项目窗口通用）
./install.sh --global

# 2) 或安装到单个项目（随团队仓库共享）
./install.sh --workspace /path/to/your-project

# 3) 兼容 Claude Code 全局 Skill
./install.sh --claude

# 开发者软链安装 / 一键卸载
./install.sh --global --symlink
./install.sh --global --uninstall
```

> 安装完成后，新开一个 Antigravity 对话即可自动发现 `codex-orchestrator` Skill。如果你或朋友使用的是不支持 Skill 的工具（如纯 Gemini CLI / Cursor / 自定义 Agent），直接复制 [prompts/standalone-system-prompt.md](./prompts/standalone-system-prompt.md) 放进系统提示词即可使用。

---

## 日常怎么用

装好 Skill 后不需要记参数，直接用自然语言发指令（更多中英文模板见 [prompts/dispatch-examples.md](./prompts/dispatch-examples.md)）：

- **默认最稳派活（默认 20 分钟巡检汇报，最多 3 轮审修）**
  > 把 `/path/to/repo` 的认证模块重构派给 Codex 做，补齐单测并跑通 `pytest`，做完帮我独立 review diff。
- **自定义巡检频率与汇报风格**
  > 把 `/path/to/repo` 的性能优化派给 Codex（开 worktree 隔离），每 10 分钟巡检一次，正常推进时静默，卡死或做完再提醒我。
- **秒读 Codex App 会话并接力**
  > 快速读取 `codex://threads/<uuid>`，总结做到哪一步、当前是否在跑，然后用 `queue` 模式继续派下一步任务。
- **拉起本地看板实时围观**
  > 帮我启动本地看板看所有 Codex 子进程的输出。

---

## 轻量可视化看板

启动方式（仅绑定 `127.0.0.1`，不对外暴露，端口占用自动顺延）：

```bash
python3 ~/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py dashboard --open
```

**界面亮点：**
- **清晰标注模型与档位**：顶部路由与每条对话卡片直接显示 `✦ Gemini 4 Neon · High`、`◈ gpt-6.2-sol · xhigh` / `max`（自动读取运行记录与 Codex 本地状态库）。
- **重点突出思考与结论**：Codex 思维链采用柔和靛蓝左竖条卡片默认展开；回复正文支持完整 Markdown 表格、有序列表、引用与代码块。
- **工具调用极简收缩**：连续的命令执行与文件改动自动聚合为一行轻量虚线折叠条（如 `⚡ 6 次工具调用 · 点击展开`），点开可逐条查看命令与退出码，且 2 秒自动刷新时保留你的展开状态。
- **双视图浏览**：左侧一键切换「子进程任务」与「全部本地 Codex 会话」，支持按 Round 切换多轮返工记录、查看 `Git Diff` 与一键复制 `codex resume` 命令。

---

## 命令行速查

```bash
SCRIPT="$HOME/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py"

# 1. exec 模式派活（最稳，支持 --worktree / --sandbox / --orchestrator-label）
python3 "$SCRIPT" exec-run \
  --repo /path/to/repo \
  --prompt "修复 parser 边界问题并运行 pytest" \
  --orchestrator-label "Gemini 4 Neon · High"

# 2. 使用临时 prompt 文件并发送后自动删除（零残留）
python3 "$SCRIPT" exec-run --repo /path/to/repo --prompt-file /tmp/brief.md --delete-prompt-file

# 3. 列出当前仓库最近的 Codex App/CLI 线程（只读）
python3 "$SCRIPT" list-threads --cwd /path/to/repo

# 4. queue 模式投递到已有 App/CLI 线程并事件等待本轮完成
python3 "$SCRIPT" queue-run --thread-id "codex://threads/<uuid>" --prompt "补充回归测试"

# 5. 秒读任意线程（--final-only 省 Token，跳过过程播报）
python3 "$SCRIPT" read-thread "codex://threads/<uuid>" --final-only --last-messages 8

# 6. 看门狗巡检（默认精简 3 行输出，--json 查看完整明细）
python3 "$SCRIPT" inspect --task-id <task_id>

# 7. 启动轻量本地可视化看板
python3 "$SCRIPT" dashboard --port 8765 --open

# 8. 列出 / 清理旧运行记录
python3 "$SCRIPT" list-runs
python3 "$SCRIPT" cleanup --keep-days 7
```

---

## 仓库结构

```text
Antigravity-codex-orchestrator/
├── README.md                          # 中文主文档（默认）
├── README_EN.md                       # English documentation
├── LICENSE                            # MIT License
├── install.sh                         # 一键安装 / 卸载脚本（Antigravity / Workspace / Claude）
├── skill/
│   └── codex-orchestrator/
│       ├── SKILL.md                   # Agent Skill 规范、省 Token 与编排协议
│       ├── scripts/
│       │   ├── codex_orchestrator.py  # 零依赖核心调度与监控脚本
│       │   └── dashboard.py           # 零依赖本地可视化看板服务 (127.0.0.1)
│       └── resources/
│           ├── dashboard.html         # 现代单页 UI（明暗主题、思维链、折叠工具、Diff）
│           └── result_schema.json     # 可选严格结构化输出 JSON Schema
├── prompts/
│   ├── dispatch-examples.md           # 中英文日常派活 / 监控 / 速读 Prompt 示例
│   ├── task-brief-template.md         # 省 Token 的结构化任务单模板
│   └── standalone-system-prompt.md    # 非 Skill 环境的通用 System Prompt
└── tests/
    └── test_orchestrator.py           # 12 项离线单测（无需网络与 API Key）
```

---

## 环境变量与自测

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CODEX_ORCH_STATE_DIR` | `~/.gemini/antigravity/codex-runs` | 调度日志与运行状态存放目录 |
| `CODEX_ORCH_CALLER_LABEL` | `Gemini` | 默认主控模型+档位标签（如 `Gemini 4 Neon · High`） |
| `CODEX_HOME` | `~/.codex` | 本地 Codex 状态与会话目录 |
| `CODEX_BIN` | `codex` | 自定义 `codex` 可执行文件路径 |

运行离线自测（不消耗任何 API 额度）：

```bash
python3 -m unittest discover -s tests -v
```

---

## 常见问题（FAQ）

**Q：会修改或破坏我本地 `~/.codex/state_*.sqlite` 吗？**
不会。脚本始终使用 **SQLite 只读连接**（`file:...?mode=ro`）读取元信息，只读解析 rollout `.jsonl`，所有调度数据都独立存放在 `CODEX_ORCH_STATE_DIR`。

**Q：为什么默认推荐用本地看板，而不是把 `exec-run` 塞进 Codex Desktop 侧边栏？**
Codex Desktop 的侧边栏会按自身内嵌进程与 `originator` 过滤，外部 CLI 新建的线程不会自动刷新进去。用内置的轻量本地看板不仅完全不受 Codex Desktop 私有状态限制，还能同时监控多个 `--worktree` 并发子进程、折叠冗长工具调用，并同时展示双方模型的真实名称与推理档位。

**Q：如何避免两个 AI 互相挑刺死循环？**
内置默认 `max_rounds = 3` 返工上限；达到上限或遇到需求歧义时自动停机并汇总给用户拍板。

---

## License

[MIT](./LICENSE)
