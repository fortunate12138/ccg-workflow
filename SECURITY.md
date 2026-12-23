# 安全政策（Security Policy）

## 支持的版本

| 版本 | 安全更新支持 |
| :--- | :---: |
| `1.4.x` | 支持 |
| `1.3.x` | 支持 |
| `< 1.3.0` | 不支持（内部历史版本） |

---

## 报告安全漏洞

如果你在 `ccg-workflow` 中发现了潜在的安全漏洞（例如命令注入、安装器路径越界删除、凭据泄露风险等），**请勿直接在公开 Issue 中披露完整利用细节**：

1. **推荐渠道**：通过 GitHub 仓库的 **Private Vulnerability Reporting（私密漏洞报告）** 提交：  
   `https://github.com/fortunate12138/ccg-workflow/security/advisories/new`
2. 若属于不包含敏感利用载荷的一般性安全加固建议，可直接提交公开 GitHub Issue 讨论。

维护者会在收到报告后尽快确认影响范围、制定修复方案并在发布补丁后致谢。

---

## 安全模型与使用注意事项

### 1. 无头子 CLI 写权限模式（`bypassPermissions` 警示）

- 当 `ccg_runner.py claude-exec` 以 `--sandbox workspace-write`（默认写模式）启动本地 Claude Code CLI 时，为防止后台无头子进程因等待交互式终端确认而永久挂起，默认会传递 `--permission-mode bypassPermissions`。
- 当使用 `--sandbox read-only`（如只读架构审计或交叉审查）时，Runner 强制使用只读的 `plan` 权限模式。
- **加固建议**：
  - 仅在受信任的代码仓库与分支上运行写模式 `/ccg` 工作流；
  - 如需收紧默认写权限，可导出环境变量 `CCG_CLAUDE_WRITE_PERMISSION_MODE=acceptEdits`（或在单次调用时显式传入 `--permission-mode acceptEdits`）。

### 2. 凭据、隐私与 `.ccg/` 状态隔离

- **切勿提交密钥与运行态目录**：请确保业务项目将 `.ccg/`、`.env` 等列入 `.gitignore`。`<workdir>/.ccg/` 中可能包含任务提示词、代码 Diff 片段与会话元数据。
- **外部模型分流边界**：启用 `gemini-web-bridge` MCP 或 `gemini-api` CLI 分流时，严禁向外部服务发送真实 API 密钥、私钥或生产凭据。`~/.config/gemini-api/env`（或 `CCG_GEMINI_API_ENV_FILE`）中的 `GEMINI_API_KEY` 在 `doctor` 与 `config` 输出中始终自动掩码。
- **邮箱默认脱敏**：`route` 与 `doctor` 默认通过掩码输出账号邮箱（如 `a***@example.com`），仅在显式设置 `CCG_SHOW_EMAIL=1` 时显示明文。

### 3. 可选运行时策略（默认关闭）

- `CCG_CODEX_ACCOUNT_GUARD`（默认 `off`）与 `CCG_CLAUDE_ISOLATION_GUARD`（默认 `off`）均为客户端侧辅助策略开关，用于帮助有特定合规或账号隔离需求的开发者做本地路由分流，**不能替代**操作系统级网络防火墙、容器沙箱或最小权限凭据管理。

### 4. 安装器安全边界

- `install/install.py` 将所有写入的文件路径与 SHA-256 记录在目标目录内的 `.ccg-install.json`，并在 `CLAUDE.md` / `AGENTS.md` 中严格限定托管标记块范围。
- 执行 `uninstall` 时**仅删除安装清单登记的文件并移除托管块**，遇到未受管的非空目标目录会以退出码 `3` 中止，防止误删用户自有文件。
