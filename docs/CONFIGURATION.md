# 配置参考（`docs/CONFIGURATION.md`）

`ccg-workflow` 采用**零硬编码可移植配置**设计。所有路径、代理、模型 ID、冷却时长与可选安全策略均支持通过环境变量覆盖。

**配置优先级**：`CLI 命令行参数` > `环境变量 (CCG_*)` > `内置默认值`。

你可以随时运行以下命令查看当前环境中解析生效的完整配置（密钥与邮箱自动掩码）：

```bash
python3 skills/ccg/scripts/ccg_runner.py config
python3 skills/ccg/scripts/ccg_runner.py config --json
python3 skills/ccg/scripts/ccg_runner.py --version
```

快速模板请参考 [`examples/ccg.env.example`](../examples/ccg.env.example) 与 [`examples/ccg_personal_policy.example.json`](../examples/ccg_personal_policy.example.json)。

---

## 环境变量完整清单

| 变量名 | 默认值 | 取值 / 说明 |
| :--- | :--- | :--- |
| `CCG_HARNESS` | 未设置（自动检测） | 强制指定宿主 Harness：`antigravity` \| `claude-code` \| `codex`。检测优先级见 [`docs/ARCHITECTURE.md`](./ARCHITECTURE.md)。 |
| `CCG_RUNNER` | 未设置（按技能目录推导） | 在 Shell / 技能提示词中覆盖 `ccg_runner.py` 的绝对路径。 |
| `CCG_SCRATCH_DIR` | `${ANTIGRAVITY_GEMINI_DIR:-~/.gemini}/antigravity/scratch` | 未显式指定工作区时的默认临时项目根目录。 |
| `CCG_IDE_INSTALL_DIR` | 未设置（保护关闭） | 可选的 IDE 自身安装目录路径；设置后可防止误将 IDE 程序目录作为项目 `workdir` 写入状态。 |
| `CCG_PROXY` | 未设置 → 读取 `~/.profile` | 子 CLI 进程（Claude / Codex / Gemini API）使用的代理 URL（如 `http://127.0.0.1:<port>`）；设为 `off` 或 `none` 强制禁用代理；若均未配置则直连，**无任何硬编码端口兜底**。 |
| `CCG_CLAUDE_BIN` | 自动探测 | 覆盖本地 `claude`（Claude Code CLI）可执行文件路径。 |
| `CCG_CODEX_BIN` | 自动探测 | 覆盖本地 `codex`（OpenAI Codex CLI）可执行文件路径。 |
| `CCG_GEMINI_API_BIN` | 自动探测 | 覆盖官方 `gemini-api` CLI 可执行文件路径。 |
| `CCG_GEMINI_API_ENV_FILE` | `~/.config/gemini-api/env` | 读取 `GEMINI_API_KEY` 的环境文件路径（当当前进程环境中未直接导出 `GEMINI_API_KEY` 时使用；`doctor`/`config` 输出均掩码）。 |
| `CCG_ALLOW_EXTERNAL_GEMINI` | 未设置（遵循 Phase 2 决议） | 控制是否允许路由或 `exit 42` 降级到外部 `gemini-api` CLI：未设置时默认遵循 Phase 2 `grill-me` 用户决议（`off` / `review_only` / `all`）；设为 `0` / `off` / `false` 完全禁用外部 Gemini 降级（直接回退至 `host` 或内置模型）；设为 `review_only` 仅允许在交叉审查（`gemini-review`）时使用；设为 `1` / `on` / `true` / `all` 全部允许。 |
| `CCG_CLAUDE_CLI_MODEL` | `opus` | `route` 与 `claude-exec` 调用本地 Claude Code CLI 时的默认模型别名或完整模型 ID。 |
| `CCG_OPUS_MODEL` | `claude-opus-5-5-high` | Antigravity Tier 2 主控架构师 Swarm 模型 ID（同时作为 `--opus-model` 默认值）。 |
| `CCG_CARBON_MODEL` | `gemini-4-carbon-high` | Antigravity Tier 3 主控兜底与前端主力模型 ID（同时作为 `--carbon-model` 默认值）。 |
| `CCG_NEON_MODEL` | `gemini-4-neon-high` | Antigravity 后端与交叉审查降级 Swarm 模型 ID（同时作为 `--neon-model` 默认值）。 |
| `CCG_HELIUM_MODEL` | `gemini-helium-high` | Antigravity 前端与长上下文角色的备用模型 ID。仅当新变量未设置时，才原样使用已弃用的 `CCG_HYDROGEN_MODEL`。两个变量的空串或纯空白值都视为未设置。 |
| `CCG_CODEX_DEFAULT_MODEL` | `gpt-6.2-sol` | Codex CLI 默认模型 ID（注：若 `~/.codex/config.toml` 中已配置顶层 `model`，则优先使用 `config.toml` 中的设置）。 |
| `CCG_GEMINI_API_MODEL` | `gemini-4-neon` | `gemini-exec` 子命令的默认生成模型 ID。 |
| `CCG_GEMINI_API_REVIEW_MODEL` | `gemini-4-neon` | `gemini-review` 子命令的默认代码审查模型 ID。 |
| `CCG_GEMINI_API_PING_MODEL` | `gemini-3.5-flash-lite` | `doctor --ping` 连通性探测使用的轻量模型 ID。 |
| `CCG_CODEX_ACCOUNT_GUARD` | `off` | 可选 Codex 个人账号策略：`off`（默认关闭）\| `personal`（开启后校验 `${CODEX_HOME:-~/.codex}/auth.json` 为 `plus`/`pro`/`free` 个人工作区，拦截 `business`/`team`/`enterprise`/`edu` 企业工作区并自动降级）。 |
| `CCG_CODEX_ALLOWED_EMAILS` | 空 | 当 `CCG_CODEX_ACCOUNT_GUARD=personal` 时生效：逗号分隔的允许账号邮箱白名单（如 `you@example.com`）。 |
| `CCG_CODEX_POLICY_FILE` | `${CODEX_HOME:-~/.codex}/ccg_personal_policy.json` | 当 `CCG_CODEX_ACCOUNT_GUARD=personal` 时生效：个人邮箱白名单 JSON 文件路径（格式见 [`examples/ccg_personal_policy.example.json`](../examples/ccg_personal_policy.example.json)）。 |
| `CCG_CLAUDE_ISOLATION_GUARD` | `off` | 可选 Claude CLI 基础设施隔离与提示词脱敏 Guard：`off`（默认关闭）\| `on`（开启后扫描目标与提示词中的非回环 IP、SSH/SCP、`.cn` 域名及国内云基础设施关键词，命中时以退出码 `44` 拦截并分流至 Gemini/宿主）\| `redact`（开源版**仅脱敏提示词与自动注入内容**，工作区磁盘文件保持原值 `workspace_files: "unprotected"`；配合 `english prepare\|commit` 维护纯英文 Brief；有替换且处于 `workspace-write` 时以退出码 `45` 硬停防污染）。`route` / `init` / `claude-exec` 可通过 `--claude-policy off\|on\|redact\|isolate` 按次覆盖；显式 `--isolate-claude` 始终优先（与 `--claude-policy off\|redact` 冲突时返回 `exit 44`）；已有 `claude_cli_isolated` 锁仅在显式传 `--claude-policy redact` 时清除。 |
| `CCG_ISOLATION_PATTERNS_FILE` | 未设置 | 当 `CCG_CLAUDE_ISOLATION_GUARD=on` 时，可指定自定义正则规则文件路径（每行一条正则表达式，追加到内置隔离规则之后）。 |
| `CCG_REDACTION_STATE_DIR` | POSIX：`${XDG_STATE_HOME:-~/.local/state}/ccg-workflow/redaction`<br>Windows：`%LOCALAPPDATA%\ccg-workflow\redaction` | `redact` 模式下映射库目录，按工作区路径 SHA-256 存为 `<workdir-hash>.json`（附带 `.lock` 锁文件）。必须位于工作区之外且不可为符号链接（否则 `exit 45` `unsafe_vault_path`）。POSIX 上自动将专用目录设为 `0700`、映射文件设为 `0600`；Windows 存于用户 `LOCALAPPDATA` 目录，**不保证 POSIX 权限**。启动 `claude` 时自动从子进程环境中剥离本变量。 |
| `CCG_VAULT_FILE` | 未设置 | 可选：显式覆盖单个脱敏映射库 JSON 文件路径（优先于 `CCG_REDACTION_STATE_DIR`）。同样必须位于工作区之外且不可为符号链接，并在启动 `claude` 时从子进程环境中剥离。 |
| `CCG_SHOW_EMAIL` | `0` | `route` / `doctor` / 状态记录中是否展示明文邮箱：`0`（默认掩码为 `a***@example.com`）\| `1`（显示完整邮箱）。 |
| `CCG_CLAUDE_WRITE_PERMISSION_MODE` | `bypassPermissions` | `claude-exec --sandbox workspace-write` 传给 Claude CLI 的默认 `--permission-mode`（可改为 `acceptEdits` 等更严格模式，详见 [`SECURITY.md`](../SECURITY.md)）。 |
| `CCG_CLAUDE_PROBE_TIMEOUT_SCALE` | `1.0` | Claude CLI `--version`（基准 15s）与登录态探测（基准 25s，均自动重试 1 次）的浮点超时倍率（慢速容器或远程挂载环境下可适当调大，如 `2.0`）。 |
| `CCG_CLAUDE_SANDBOX` | `off` | Claude CLI 沙箱包装器模式：`off`（默认 `direct` 模式，标准 `claude` 行为不变，`--add-dir` 直接透传宿主机路径，不改写提示词，不传 `--tools`）\| `mapped`（路径映射沙箱包装器模式，适配自建容器/bwrap 包装器将 `workdir` 挂载至 `/workspace`、`--add-dir` 只读挂载至 `/refs/<alias>` 的场景，自动改写提示词路径并注入沙箱说明）。 |
| `CCG_CLAUDE_SANDBOX_WORKSPACE` | `/workspace` | `CCG_CLAUDE_SANDBOX=mapped` 模式下，`workdir` 在沙箱包装器内的挂载路径。 |
| `CCG_CLAUDE_SANDBOX_REFS_ROOT` | `/refs` | `CCG_CLAUDE_SANDBOX=mapped` 模式下，`claude-exec --add-dir <dir>` 只读引用目录在沙箱内的挂载根路径（实际挂载为 `<root>/<alias>`）。 |
| `CCG_CLAUDE_SANDBOX_READONLY_TOOLS` | `Read,Glob,Grep` | `CCG_CLAUDE_SANDBOX=mapped` 模式下只读运行时（`--sandbox read-only` / `plan` 或 `workdir` 未挂载）传给 `--tools` 的工具白名单。 |
| `CCG_CLAUDE_SANDBOX_WRITE_TOOLS` | `Read,Glob,Grep,Edit,Write` | `CCG_CLAUDE_SANDBOX=mapped` 模式下可写运行时（`--sandbox workspace-write`）传给 `--tools` 的工具白名单（无 Shell/Bash 工具时由外部宿主执行构建与测试，不触发 Tier 1 降级）。 |
| `CCG_CLAUDE_SANDBOX_FILE_TOOLS` | `1` | `CCG_CLAUDE_SANDBOX=mapped` 模式下是否向 `claude` 传递 `--tools` 文件工具白名单（设为 `0` 时不传 `--tools`，适配不支持文件工具的包装器）。 |
| `CCG_CLAUDE_SANDBOX_RO_ENV` | `CCG_SANDBOX_WORKSPACE_RO` | `CCG_CLAUDE_SANDBOX=mapped` 模式下处于只读状态时向子进程导出的环境变量名（值为 `1`；可写模式下自动从子进程环境中移除；可自定义为自有沙箱包装器识别的变量名）。 |
| `CCG_CLAUDE_SANDBOX_DENY_FILE` | 未设置 | 可选的禁止挂载路径前缀列表文件（每行一个路径前缀，追加到内置敏感目录如 `/`、`/etc`、`$HOME`、`~/.ssh`、`~/.aws` 等保护列表之后）。 |
| `CCG_CLAUDE_COOLDOWN_SECONDS` | `1800` | 本地 Claude Code CLI 触发限流/额度耗尽（`exit 42`）后的自动冷却秒数（可通过 `--retry-claude` 提前重试）。 |
| `CCG_CODEX_COOLDOWN_SECONDS` | `1800` | 本地 Codex CLI 触发限流/额度耗尽（`exit 42`）后的自动冷却秒数（可通过 `--retry-codex` 提前重试）。 |
| `CCG_SIMULATE_CLAUDE_QUOTA` | 未设置 | 测试钩子：模拟 Claude Code CLI 额度耗尽以验证 `exit 42` 降级链路。 |
| `CCG_SIMULATE_CODEX_QUOTA` | 未设置 | 测试钩子：模拟 Codex CLI 额度耗尽以验证 `exit 42` 降级链路。 |

---

## `config` 子命令输出结构（`--json`）

`python3 skills/ccg/scripts/ccg_runner.py config --json [--harness <H>]` 返回如下顶层 JSON 键，便于排障或自动化脚本消费：

- `version`：当前插件/Runner 版本号（如 `"1.5.0"`）。
- `harness` / `harness_reason`：生效的宿主（`antigravity` \| `claude-code` \| `codex`）及判定来源（`flag` / `env:CCG_HARNESS` / `state` / 环境标记 / `default`）。
- `paths`：`{scratch_dir, ide_install_dir, gemini_api_env_file, codex_policy_file}`（当设置了 `CCG_CLAUDE_ISOLATION_GUARD`、`CCG_REDACTION_STATE_DIR` 或 `CCG_VAULT_FILE` 任一变量时，还会包含 `paths.redaction_state_dir` 以及顶层 `claude_isolation_guard` 与 `redaction_state_dir`）。
- `proxy`：解析生效的代理地址（未启用时为 `null`）。
- `models`：各角色与子命令当前生效的模型映射。Antigravity 的 `route` 输出中，`frontend_and_context.fallback` 与 `models.helium` 的值相同。
- `guards`：`{"codex_account": "off"|"personal", "claude_isolation": "off"|"on"|"redact", "allow_external_gemini": "auto"|"off"|"review_only"|"all"}`。
- `show_email`：布尔值，是否明文显示邮箱。
- `claude_write_permission_mode`：`claude-exec` 写模式权限配置。
- `claude_sandbox`：Claude 沙箱包装器配置块（当前生效的 `mode`、`workspace`、`refs_root`、`readonly_tools`、`write_tools`、`file_tools`、`ro_env`、`deny_file` 等）。
- `binaries`：`{"claude": ..., "codex": ..., "gemini_api": ...}` 可执行文件探测路径。

此外，`doctor` 子命令的 `claude_cli` 对象包含 `sandbox`（`"direct"` \| `"mapped"`）与 `file_tools_enabled`；`claude-exec` 的 JSON 结果与任务报告均包含 `claude_sandbox{mode, workspace, workspace_access, refs, requested_tools, init_tools}` 与从流式初始化事件采集的 `init_tools` 列表；在 `redact` 模式下，`claude-exec` 还会返回 `redaction{"scope":"prompt","workspace_files":"unprotected","replacements":N,"counts":{...},"unresolved":[...],"standin_ranges":[...],"generation":G,"quoted_cjk_literals":[...]}`。

---

## `english prepare|commit` 与 `--claude-policy` 用法

在启用 `CCG_CLAUDE_ISOLATION_GUARD=redact` 或 `--claude-policy redact` 时，Runner 要求 `.ccg/goal.md`、`.ccg/decisions.md` 及对应 `resume_*_prompt.txt` 存在同步的纯英文译本（`.ccg/goal.en.md`、`.ccg/decisions.en.md`、`resume_<id>_prompt.en.txt`），可通过以下子命令维护：

```bash
# 1. 按条目脱敏并列出缺失或过期的条目（仅输出未同步条目，含 id / kind / source_hash / redacted_text / expected_standins）
python3 skills/ccg/scripts/ccg_runner.py english prepare --workdir /path/to/project [--task-id <id>] [--add-dir <dir>] --json

# 2. 校验英文译文并原子写入 *.en.md / *.en.txt（支持 --input-file 或 --input-json）
python3 skills/ccg/scripts/ccg_runner.py english commit --workdir /path/to/project --input-json '{"entries":[{"id":"decisions:1","source_hash":"<sha256>","english_text":"..."}]}' --json

# 3. 按次切换策略（route / init / claude-exec 均支持 --claude-policy off|on|redact|isolate）
python3 skills/ccg/scripts/ccg_runner.py route --workdir /path/to/project --claude-policy redact
python3 skills/ccg/scripts/ccg_runner.py claude-exec --workdir /path/to/project --task-id audit --sandbox read-only --claude-policy redact --prompt "Review the architecture."
```

- **权限与安全说明**：
  - 映射库位于工作区外部目录（`CCG_REDACTION_STATE_DIR`），POSIX 环境自动执行 `0700`（专用目录）与 `0600`（映射 JSON 文件）；Windows 使用用户目录（`%LOCALAPPDATA%\ccg-workflow\redaction`），**不保证 POSIX 权限**。
  - 若 `claude-exec` 处于 `redact` 模式且 `decisions.en.md` / `goal.en.md` / `resume_*_prompt.en.txt` 缺失、哈希过期、正文含非代码区中日韩字符、替身种类/次数不匹配或夹带未脱敏敏感信息，将以退出码 **`45`**（`action="UPDATE_ENGLISH_BRIEF_AND_RETRY"`）拦截，绝不回退发送中文原稿。
  - 若 `redact` 模式下发生至少一处替换且使用 `--sandbox workspace-write`，将以退出码 **`45`**（`reason="redacted_workspace_write"`、`action="USE_READ_ONLY_OR_DISABLE_REDACTION"`）硬停；只读模式（`--sandbox read-only`）或零替换场景下可正常运行。
