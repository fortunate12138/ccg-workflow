# 贡献指南（Contributing Guide）

感谢你对 `ccg-workflow` 的关注与贡献！为确保三端（Antigravity / Claude Code / Codex）兼容性、零外部依赖与零隐私泄露，提交代码或文档前请阅读以下规范。

---

## 1. 开发环境要求

- **Python `>= 3.9`**（核心脚本 `skills/ccg/scripts/ccg_runner.py`、`install/install.py` 与 `tools/leak_scan.py` **仅允许使用 Python 标准库**，请勿引入任何第三方 `pip` 依赖）。
- 本地测试安装器或 Runner 时，请始终使用 `--home <临时目录>` 或临时 `HOME` 隔离环境，**切勿在测试脚本中直接读写宿主机真实的 `~/.gemini`、`~/.claude` 或 `~/.codex`**。

---

## 2. 运行测试与质量门禁

提交 Pull Request 前，请在仓库根目录执行以下全部检查：

### 2.1 单元测试

```bash
python3 -m unittest discover -s tests -v
```

### 2.2 零隐私/凭据泄露扫描

使用内置的 `tools/leak_scan.py` 检查工作区，并在命令行运行时通过 `--deny` 传入你本机的用户名、私人邮箱或私有端口（**严禁将任何真实个人敏感词硬编码写进仓库源码或测试文件中**）：

```bash
python3 tools/leak_scan.py . --deny "<your-local-username>" --deny "<your-private-email>" --deny "<your-private-port>"
```

### 2.3 五份清单语法与版本一致性校验

每次修改插件元数据或升级版本号时，以下五份清单必须保持合法的 JSON 格式（无注释）且 `version` 完全一致，同时 Antigravity 根 `plugin.json` 仅允许包含规范顶层字段：

- `plugin.json`
- `.claude-plugin/plugin.json`
- `.claude-plugin/marketplace.json`
- `.codex-plugin/plugin.json`
- `.agents/plugins/marketplace.json`

```bash
for f in plugin.json .claude-plugin/plugin.json .claude-plugin/marketplace.json .codex-plugin/plugin.json .agents/plugins/marketplace.json examples/ccg_personal_policy.example.json; do
  python3 -m json.tool "$f" >/dev/null && echo "OK $f"
done
```

---

## 3. 架构与代码风格约定

1. **单一事实来源（Single Source of Truth）**：
   - `skills/ccg/SKILL.md`、`skills/ccg/references/*` 与 `skills/ccg/scripts/ccg_runner.py` 由三端宿主共用，请勿为不同宿主复制分叉多份技能目录或 Runner 脚本。
   - 宿主专属拓扑说明应维护在 `skills/ccg/references/harness-{antigravity,claude-code,codex}.md` 中。
2. **可移植路径与占位符规范**：
   - Python 代码中一律使用 `Path.home()` 与 `Path(__file__).resolve()`，禁止出现任何字面量用户家目录路径或硬编码本地代理端口。
   - 文档示例中的占位符统一使用：`you@example.com`、`http://127.0.0.1:<port>`（保留字面量 `<port>`）、`$HOME` 或 `~`。
3. **契约同步**：
   - 若新增或修改 `CCG_*` 环境变量、CLI 子命令、参数或退出码，必须同步更新 `docs/CONFIGURATION.md`、`docs/ARCHITECTURE.md`、`examples/ccg.env.example` 及对应单元测试。
4. **换行符与编码**：
   - 全仓使用 UTF-8 编码；除 `install/install.ps1` 使用 `CRLF` 外，其余 `.py`、`.sh`、`.md`、`.json` 文件统一使用 `LF` 换行符（见 `.gitattributes`）。
5. **Git 提交建议**：
   - 建议使用清晰的语义化提交信息（如 `feat: ...`、`fix: ...`、`docs: ...`、`test: ...`），并在提交前确认 `git config user.email`（推荐使用 GitHub `users.noreply.github.com` 隐私邮箱）。
