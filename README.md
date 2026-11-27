# Antigravity-codex-orchestrator

<p align="center">
  <strong>让 Antigravity 统筹与审查，让本地 Codex 动手写代码。</strong><br />
  一套轻量、稳定、自带实时看板的本地多模型协同工作流。
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/Dependencies-Zero-10B981" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Linux-111827" alt="macOS | Linux" />
  <img src="https://img.shields.io/badge/License-MIT-6366F1" alt="MIT License" />
  <a href="./README_EN.md"><img src="https://img.shields.io/badge/English-README-gray" alt="English README" /></a>
</p>

<p align="center">
  <img src="./docs/dashboard-preview.png" alt="Antigravity-codex orchestrator 本地看板预览" width="100%" />
</p>

---

## 这是什么？

写复杂代码时，单个模型往往顾此失彼：拆需求、看全局、做代码审查是一套思路，深入仓库改代码、跑测试、修细节又是另一套工作。

**Antigravity-codex-orchestrator** 把两件事拆开配合：

- **Antigravity（Gemini）**：负责理清目标、划定改动范围、盯进度、审 diff 和做最终验收。
- **本地 Codex（GPT）**：负责在你的代码仓库里真正动手改文件、跑命令、过测试。

你只需要像平常一样提一句需求，派发、定时跟进、自动回收结果、审查打回修改，整条链路自动跑完；同时附带一个纯本地网页看板，随时点开就能清楚看到每个后台任务在做什么。

---

## 核心特性

### 1. 发完就走，做完自动交接
- 后台启动本地 Codex 任务，完成后自动把结果交回主控端验收，不需要手动来回复制粘贴。
- 长任务支持按自定义间隔定时查看进度（默认 **20 分钟**，可随时改成 10 分钟、15 分钟，也可以选择“正常时保持静默，异常或完成再提醒”）。
- 验收发现问题时自动整理具体修改意见打回下一轮，默认最多 **3 轮**，避免来回空转。

### 2. 自带轻量本地看板，过程一目了然
后台任务不再是黑盒。运行一行命令即可在浏览器打开本地看板（仅监听 `127.0.0.1`）：
- **模型与档位清晰可见**：直接标注双方实际使用的模型与推理档位（例如 `Gemini 4 Neon · High → gpt-6.2-sol · xhigh`）。
- **正文与思维链优先展示**：Codex 的思考过程默认清晰展开，输出支持完整 Markdown 表格与代码块。
- **工具记录默认收起**：连续的命令执行与文件改动自动收拢成紧凑的一行，点开即可查看具体命令和输出，不干扰阅读正文。
- **一站查看多轮记录与改动**：支持按轮次切换、查看 `git diff`、明暗主题切换，以及一键复制 `codex resume` 命令随时接管。

### 3. 无缝衔接你已有的 Codex 会话
- **一键速读会话**：直接粘贴 Codex 里的 `codex://threads/<uuid>` 链接，快速读取前因后果与当前状态（支持 `--final-only` 只看关键结论，大幅节省上下文）。
- **两种运行方式按需切换**：
  - `exec-run`（默认）：独立后台执行，最稳，支持 `--worktree` 隔离改动、支持多任务并发。
  - `queue-run`：直接向已打开的 Codex 会话续派下一步任务，并监听本轮完成事件自动回收结果。

### 4. 轻量、干净、零依赖
- 纯 Python 3.9+ 标准库编写，无需安装任何第三方包。
- 运行日志统一保存在独立状态目录，不往你的目标仓库里产生杂乱文件；临时 prompt 支持读完自动清理。
- 交接默认精简摘要，减少无效上下文和 Token 消耗。

---

## 工作流程

```mermaid
flowchart LR
    A["你提出需求<br/>(可选监控间隔与汇报方式)"] --> B["Antigravity 拆解任务<br/>派发给本地 Codex"]
    B --> C["Codex 后台执行<br/>(本地看板实时可查)"]
    C -.->|"每隔 N 分钟自动查看"| D["检查进度 / 报错 / 改动"]
    D -.->|"正常推进"| C
    C -->|"本轮结束自动通知"| E["Antigravity 独立审 diff & 验证"]
    E -->|"需要修改 (≤3 轮)"| B
    E -->|"验收通过"| F["交付总结 + 接管命令"]
```

---

## 快速开始

### 环境要求
- macOS 或 Linux
- Python >= 3.9
- 本地已安装并登录 [OpenAI Codex CLI](https://github.com/openai/codex)

### 安装

```bash
git clone https://github.com/cyborvirtue/Antigravity-codex-orchestrator.git
cd Antigravity-codex-orchestrator

# 全局安装（推荐，所有项目通用）
./install.sh --global

# 或仅安装到当前项目目录
./install.sh --workspace /path/to/your-project
```

安装完成后，新开一个 Antigravity 对话即可自动生效。

---

## 日常使用示例

直接用自然语言跟 Antigravity 说即可（更多模板见 [prompts/dispatch-examples.md](./prompts/dispatch-examples.md)）：

- **派发任务并自动验收（默认每 20 分钟跟进一次）**
  > 把 `/path/to/repo` 的认证模块重构派给 Codex，补齐单元测试并跑通 `pytest`，做完后帮我审查 diff。

- **自定义跟进频率与汇报风格**
  > 把性能优化派给 Codex（开 worktree 隔离），每 10 分钟看一次进度，正常时不用打扰我，遇到问题或完成后再告诉我。

- **速读并接力已有 Codex 会话**
  > 读一下这条会话 `codex://threads/<uuid>`，总结目前进度，然后接着把剩余测试补完。

- **打开本地看板**
  > 帮我启动本地看板，我想看一下刚才派出去的子进程输出。

---

## 本地看板

也可以随时在终端手动启动：

```bash
python3 ~/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py dashboard --open
```

默认打开 `http://127.0.0.1:8765`（端口被占用时会自动顺延），左侧可切换查看「子进程任务」和「全部本地 Codex 会话」。

---

## 命令行参考

如果希望在脚本或终端中直接调用：

```bash
SCRIPT="$HOME/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py"

# 后台派发任务（默认模式）
python3 "$SCRIPT" exec-run \
  --repo /path/to/repo \
  --prompt "修复解析器边界问题并运行 pytest" \
  --orchestrator-label "Gemini 4 Neon · High"

# 列出当前仓库最近的 Codex 会话（只读）
python3 "$SCRIPT" list-threads --cwd /path/to/repo

# 向已有会话续派任务并等待本轮完成
python3 "$SCRIPT" queue-run --thread-id "codex://threads/<uuid>" --prompt "补充回归测试"

# 速读任意会话（--final-only 只看每轮最终回复）
python3 "$SCRIPT" read-thread "codex://threads/<uuid>" --final-only --last-messages 8

# 查看运行中任务的进度摘要
python3 "$SCRIPT" inspect --task-id <task_id>

# 打开本地看板 / 清理旧记录
python3 "$SCRIPT" dashboard --open
python3 "$SCRIPT" cleanup --keep-days 7
```

---

## 项目结构

```text
Antigravity-codex-orchestrator/
├── README.md                          # 中文说明
├── README_EN.md                       # English README
├── install.sh                         # 一键安装与卸载脚本
├── skill/
│   └── codex-orchestrator/
│       ├── SKILL.md                   # 调度与验收规范
│       ├── scripts/
│       │   ├── codex_orchestrator.py  # 核心调度、读取与巡检脚本
│       │   └── dashboard.py           # 本地看板服务 (127.0.0.1)
│       └── resources/
│           ├── dashboard.html         # 单页前端界面
│           └── result_schema.json     # 可选结构化输出格式
├── prompts/
│   ├── dispatch-examples.md           # 常用派活示例
│   ├── task-brief-template.md         # 任务单模板
│   └── standalone-system-prompt.md    # 独立提示词（不依赖 Skill 目录时使用）
└── tests/
    └── test_orchestrator.py           # 离线单元测试
```

---

## 配置项与测试

常用环境变量（均可选）：

| 环境变量 | 默认值 | 作用 |
| --- | --- | --- |
| `CODEX_ORCH_STATE_DIR` | `~/.gemini/antigravity/codex-runs` | 运行记录与日志目录 |
| `CODEX_ORCH_CALLER_LABEL` | `Gemini` | 看板中显示的主控模型与档位 |
| `CODEX_HOME` | `~/.codex` | 本地 Codex 数据目录 |
| `CODEX_BIN` | `codex` | 自定义 `codex` 可执行文件路径 |

运行离线测试（不调用任何外部接口）：

```bash
python3 -m unittest discover -s tests -v
```

---

## 常见问题

**会改动我的 Codex 本地数据库吗？**
不会。脚本对本地 Codex 状态库和会话文件全程只读，所有调度记录都保存在独立的运行目录中。

**怎么防止两个模型来回改不停？**
默认限制最多自动返工 3 轮；达到上限或遇到需求不明确时会自动停下，汇总现状交给你决定。

---

## License

[MIT](./LICENSE)
