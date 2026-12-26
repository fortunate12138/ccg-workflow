#!/usr/bin/env python3
"""/ccg workflow runner for Antigravity, Claude Code, and Codex.

Manages disk-backed checkpoints in <workdir>/.ccg/, deterministic 3-tier Lead Architect
routing (local Claude Code CLI -> Antigravity Claude Opus -> Gemini 4 Carbon), and
headless Claude Code CLI & OpenAI Codex CLI execution with automatic exit-code-42
fallback bundles when quota is exhausted.
"""

from __future__ import annotations

import argparse
import base64
import codecs
from collections import Counter
from contextlib import contextmanager
import datetime as dt
from fnmatch import fnmatchcase
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from uuid import uuid4

if os.name == "nt":
    import msvcrt
else:
    import fcntl

__version__ = "1.6.0"


def _version() -> str:
    manifest = Path(__file__).resolve().parent / "../../../plugin.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        version = data.get("version") if isinstance(data, dict) else None
        if isinstance(version, str) and version.strip():
            return version.strip()
    except (OSError, ValueError):
        pass
    return __version__


def _env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def _env_int(name: str, default: int) -> int:
    try:
        value = int(_env_str(name))
        return value if value >= 0 else default
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    value = _env_str(name).lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


def _env_path(name: str, default: Path) -> Path:
    return Path(_env_str(name, str(default))).expanduser().resolve()


def _helium_model() -> str:
    # Preserve an explicit legacy override (e.g. a pinned model ID) while trimming whitespace like other CCG_*_MODEL vars.
    return _env_str("CCG_HELIUM_MODEL", _env_str("CCG_HYDROGEN_MODEL", "gemini-helium-high"))


def _claude_sandbox_config() -> dict:
    """Only an explicit opt-in selects a path-mapping sandbox wrapper."""
    mapped = _env_str("CCG_CLAUDE_SANDBOX").lower() == "mapped"
    return {
        "mode": "mapped" if mapped else "direct",
        "workspace": _env_str("CCG_CLAUDE_SANDBOX_WORKSPACE", "/workspace").rstrip("/") or "/",
        "refs_root": _env_str("CCG_CLAUDE_SANDBOX_REFS_ROOT", "/refs").rstrip("/") or "/",
        "readonly_tools": _env_str("CCG_CLAUDE_SANDBOX_READONLY_TOOLS", "Read,Glob,Grep"),
        "write_tools": _env_str("CCG_CLAUDE_SANDBOX_WRITE_TOOLS", "Read,Glob,Grep,Edit,Write"),
        "file_tools": _env_bool("CCG_CLAUDE_SANDBOX_FILE_TOOLS", True),
        "ro_env": _env_str("CCG_CLAUDE_SANDBOX_RO_ENV", "CCG_SANDBOX_WORKSPACE_RO"),
        "deny_file": _env_str("CCG_CLAUDE_SANDBOX_DENY_FILE") or None,
    }


# Engine priority, separate from the selected models in each role's legacy fields.
TOPOLOGIES = {
    "antigravity": {
        "architect_lead": ["claude-cli", "swarm-opus", "carbon"],
        "backend_and_review": ["codex-cli", "swarm-neon"],
        "frontend_and_context": ["carbon", "helium"],
    },
    "claude-code": {
        "architect_lead": ["host"],
        "backend_and_review": ["codex-cli", "gemini-api", "host"],
        "frontend_and_context": ["gemini-api", "host"],
    },
    "codex": {
        "architect_lead": ["claude-cli", "host"],
        "backend_and_review": ["host"],
        "review": ["claude-cli", "gemini-api", "host"],
        "frontend_and_context": ["gemini-api", "host"],
    },
}
HARNESSES = tuple(TOPOLOGIES)
EXTERNAL_GEMINI_POLICIES = ("off", "review_only", "all")

_ide_dir = _env_str("CCG_IDE_INSTALL_DIR")
IDE_INSTALL_DIR = Path(_ide_dir).expanduser().resolve() if _ide_dir else None
GEMINI_DIR = _env_path("ANTIGRAVITY_GEMINI_DIR", Path.home() / ".gemini")
DEFAULT_SCRATCH_DIR = _env_path("CCG_SCRATCH_DIR", GEMINI_DIR / "antigravity" / "scratch")
CODEX_HOME = _env_path("CODEX_HOME", Path.home() / ".codex")

EXIT_QUOTA_EXHAUSTED = 42
EXIT_NEEDS_USER_DECISION = 43
EXIT_CN_POLICY_GEMINI_ONLY = 44
EXIT_REDACTION_FAILED = 45
DEFAULT_CLAUDE_CLI_ENGINE = "claude-cli"
DEFAULT_CLAUDE_CLI_MODEL = _env_str("CCG_CLAUDE_CLI_MODEL", "opus")
DEFAULT_OPUS_MODEL = _env_str("CCG_OPUS_MODEL", "claude-opus-5-5-high")
DEFAULT_CARBON_MODEL = _env_str("CCG_CARBON_MODEL", "gemini-4-carbon-high")
DEFAULT_NEON_MODEL = _env_str("CCG_NEON_MODEL", "gemini-4-neon-high")
DEFAULT_HELIUM_MODEL = _helium_model()
DEFAULT_GEMINI_API_MODEL = _env_str("CCG_GEMINI_API_MODEL", "gemini-4-neon")
DEFAULT_GEMINI_API_REVIEW_MODEL = _env_str("CCG_GEMINI_API_REVIEW_MODEL", "gemini-4-neon")
DEFAULT_GEMINI_API_PING_MODEL = _env_str("CCG_GEMINI_API_PING_MODEL", "gemini-3.5-flash-lite")
GEMINI_API_ENV_FILE = _env_path("CCG_GEMINI_API_ENV_FILE", Path.home() / ".config" / "gemini-api" / "env")
CLAUDE_COOLDOWN_SECONDS = _env_int("CCG_CLAUDE_COOLDOWN_SECONDS", 1800)
CODEX_COOLDOWN_SECONDS = _env_int("CCG_CODEX_COOLDOWN_SECONDS", 1800)
CLAUDE_WRITE_PERMISSION_MODE = _env_str("CCG_CLAUDE_WRITE_PERMISSION_MODE", "bypassPermissions")
CLAUDE_VERSION_PROBE_TIMEOUT = 15
CLAUDE_AUTH_PROBE_TIMEOUT = 25
CODEX_ACCOUNT_GUARD = "personal" if _env_str("CCG_CODEX_ACCOUNT_GUARD").lower() == "personal" else "off"
CLAUDE_ISOLATION_GUARD = "on" if _env_bool("CCG_CLAUDE_ISOLATION_GUARD") else "off"
if _env_str("CCG_CLAUDE_ISOLATION_GUARD").lower() == "redact":
    CLAUDE_ISOLATION_GUARD = "redact"
SHOW_EMAIL = _env_str("CCG_SHOW_EMAIL") == "1"
DEFAULT_CLAUDE_STREAM_IDLE_TIMEOUT_MS = 360000
DEFAULT_CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS = 360000
DEFAULT_CLAUDE_STREAM_FIRST_BYTE_TIMEOUT_MS = 360000
DEFAULT_CLAUDE_API_TIMEOUT_MS = 600000
DEFAULT_CLAUDE_HEARTBEAT_SECONDS = 30
DEFAULT_CLAUDE_SOFT_WARN_STAGES = (120, 180, 300)
DEFAULT_CLAUDE_STALL_TIMEOUT_SECONDS = 420
CODEX_DISALLOWED_PLAN_TYPES = frozenset({"business", "team", "enterprise", "edu"})
# Keep the last path component intact so a broken policy symlink is detectable.
CODEX_PERSONAL_POLICY_FILE = Path(
    _env_str("CCG_CODEX_POLICY_FILE", str(CODEX_HOME / "ccg_personal_policy.json"))
).expanduser().absolute()

VALID_PHASES = ("1_analyze", "2_plan", "3_execute", "4_review", "5_done")
VALID_STATUSES = ("in_progress", "waiting_user", "completed")
VALID_SUBTASK_STATUSES = (
    "pending", "running", "in_progress", "done", "failed", "blocked", "incomplete", "partial", "fallback_pending",
)

DECISION_BLOCK_RE = re.compile(r"<CCG_DECISION>\s*(.*?)\s*</CCG_DECISION>", re.DOTALL)
BTW_BLOCK_RE = re.compile(r"<CCG_BTW>\s*(.*?)\s*</CCG_BTW>", re.DOTALL)

CN_RESTRICTED_PATTERNS = (
    # Explicit CN server / infrastructure / region phrases (avoid matching language words like "中文"/"简体中文")
    r"中国(?:服务器|主机|节点|机房|大陆|内地|区|云|环境|代理|网络|境内|IP|ip)",
    r"国内(?:服务器|主机|节点|机房|云|环境|网络|镜像|源|接口|服务|线路|IP|ip)",
    r"大陆(?:服务器|主机|节点|机房|环境|网络|IP|ip)",
    r"ICP\s*备案|网站备案|工信部",
    # CN cloud providers & services
    r"\b(?:aliyun|aliyuncs|alibaba\s*cloud|tencentcloud|qcloud|myqcloud|huaweicloud|baidubce|volcengine|bytedance|qiniu|ucloud|jdcloud|ksyun|ctyun)\b",
    r"阿里云|腾讯云|华为云|百度云|火山引擎|七牛云|京东云|金山云|天翼云|移动云|联通云",
    r"\b(?:weixin\.qq\.com|qyapi\.weixin\.qq\.com|oapi\.dingtalk\.com|open\.feishu\.cn|alipay\.com|amap\.com|npmmirror\.com|mirrors\.aliyun\.com|mirrors\.tuna\.tsinghua\.edu\.cn|mirrors\.ustc\.edu\.cn)\b",
    r"微信支付|企业微信|企微|钉钉|飞书国内|支付宝|高德地图|百度地图",
    # CN cloud region identifiers
    r"\b(?:cn-(?:beijing|shanghai|hangzhou|shenzhen|guangzhou|chengdu|chongqing|nanjing|qingdao|zhangjiakou|huhehaote|wulanchabu|hongkong|north-\d+|east-\d+|south-\d+|southwest-\d+)|ap-(?:beijing|shanghai|guangzhou|chengdu|chongqing|nanjing|hongkong))\b",
    # .cn domains
    r"\b[a-z0-9][a-z0-9-]{1,62}(?:\.[a-z0-9-]+)*\.cn\b",
)

_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_LOOPBACK_OR_SPECIAL_IPS = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}
_LINE_CONT_RE = re.compile(r"\\\r?\n")
_SSH_VALUE_FLAGS = frozenset("BbcDEeFIiJLlmOopQRSWw")
_SFTP_VALUE_FLAGS = frozenset("BbcDFiJlLoPRsSX")
_SCP_VALUE_FLAGS = frozenset("cDFiJlLoPSX")
_RSYNC_SHORT_VALUE_FLAGS = frozenset("eBTf")
_RSYNC_LONG_VALUE_FLAGS = frozenset({
    "--rsh", "--exclude", "--include", "--exclude-from", "--include-from",
    "--files-from", "--filter", "--backup-dir", "--suffix", "--temp-dir",
    "--compare-dest", "--copy-dest", "--link-dest", "--chmod", "--chown",
    "--usermap", "--groupmap", "--bwlimit", "--port", "--sockopts",
    "--out-format", "--log-file", "--log-file-format", "--password-file",
    "--rsync-path", "--address", "--timeout", "--contimeout", "--max-size",
    "--min-size", "--modify-window", "--block-size", "--skip-compress",
    "--iconv", "--checksum-choice", "--compress-choice", "--compress-level",
    "--info", "--debug", "--outbuf", "--partial-dir",
})
_HOST_LITERAL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
_VAR_NAME_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")
_BRACE_OP_CHARS = frozenset(":-+=?#%/[,^@")
_BARE_IPV6_HEX_CHARS = frozenset("0123456789ABCDEFabcdef:.")
_USER_PART_RE = re.compile(r"^[A-Za-z0-9._${}+@-]+(?: [A-Za-z0-9._${}+@-]+)*$")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_ISO_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}$")
_URL_AUTHORITY_END_RE = re.compile(r"[/?#]")
_REDIR_SELF_RE = re.compile(r"^\d*(?:<&|>&)(?:-|\d+)$")
_REDIR_TARGET_RE = re.compile(r"^(?:\d*(?:<<-|<<<|<<|>>|<>|<&|>&|<|>)|&>>|&>)$")
_REMOTE_SCHEMES = ("rsync://", "scp://", "sftp://", "ssh://")
_NON_REMOTE_URL_SCHEMES = frozenset({
    "http", "https", "ftp", "ftps", "file", "mailto", "data",
    "ws", "wss", "git", "svn", "s3", "gs", "az", "oci", "docker",
})
_SSH_WORD_RE = re.compile(r"\bssh\b", re.IGNORECASE)
_REMOTE_CMD_HINTS = ("ssh", "sftp", "scp", "rsync")
_SHELL_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-C", "-p", "-h", "-r", "-t", "-U", "-D", "-T", "--user", "--group", "--prompt", "--host", "--role", "--type", "--chdir"}),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    "timeout": frozenset({"-k", "-s", "--kill-after", "--signal"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "sshpass": frozenset({"-p", "-f", "-d", "-P"}),
    "doas": frozenset({"-u", "-C"}),
    "runuser": frozenset({"-u", "-g", "-G", "-s", "-c", "--user", "--group", "--shell", "--command"}),
    "command": frozenset(),
    "exec": frozenset({"-a"}),
    "nohup": frozenset(),
    "time": frozenset({"-o", "-f", "--output", "--format"}),
    "setsid": frozenset(),
}
_PLACEHOLDER_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-/:")
_HTML_INLINE_TAGS = frozenset({"code", "pre", "kbd", "tt", "b", "i", "em", "strong", "span"})
_FILTER_VALUE_FLAGS = frozenset({"--exclude", "--include", "--filter", "-f", "--exclude-from", "--include-from"})
_PROMPT_PREFIXES = frozenset({"$", "%", "❯", "➜", "ps>"})
_SECRET_ENV_HINTS = ("PASS", "SECRET", "TOKEN", "PWD", "CRED")
_PASSTHROUGH_EXPANSIONS = frozenset({"$@", "$*", "${@}", "${*}"})
_PROSE_CONJUNCTIONS = frozenset({"or", "and", "then", "vs", "to", "via", "or/and", "或", "或者", "和", "及", "与"})
_SHELL_ESCAPE_METACHARS = frozenset(" \t'\"`;|&<>()#$")
_EDGE_PUNCT = "\"',?!*_“”‘’«»—。，；：！？（）【】《》「」『』、"
_CLAUSE_SEPS = frozenset("\n\r;|&()“”‘’«»")
_EN_CONTRACTIONS = frozenset({"t", "s", "m", "d", "re", "ve", "ll"})


def _clean_shell_token(tok: str) -> str:
    s = tok.strip(_EDGE_PUNCT)
    if "`" in s:
        bts = s.count("`")
        if bts == 2 and s.startswith("`") and s.endswith("`"):
            s = s[1:-1].strip(_EDGE_PUNCT)
        elif bts % 2 == 1:
            left = 0
            right = len(s)
            if s.startswith("`") and not s.endswith("`"):
                while left < right and s[left] == "`":
                    left += 1
            elif s.endswith("`") and not s.startswith("`"):
                while right > left and s[right - 1] == "`":
                    right -= 1
            s = s[left:right].strip(_EDGE_PUNCT)
    if "(" in s or ")" in s:
        opens = s.count("(")
        closes = s.count(")")
        left = 0
        right = len(s)
        while closes > opens and right > left and s[right - 1] == ")":
            right -= 1
            closes -= 1
        while opens > closes and left < right and s[left] == "(":
            left += 1
            opens -= 1
        s = s[left:right].strip(_EDGE_PUNCT)
        if len(s) >= 2 and s[0] == "(" and s[-1] == ")" and _scan_balanced_paren(s, 0) == len(s) - 1:
            s = s[1:-1].strip(_EDGE_PUNCT)
    if ("[" in s) != ("]" in s):
        left = 0
        right = len(s)
        if "[" not in s:
            while right > left and s[right - 1] == "]":
                right -= 1
        else:
            while left < right and s[left] == "[":
                left += 1
        s = s[left:right].strip(_EDGE_PUNCT)
    return s


def _scan_balanced_paren(src: str, open_idx: int) -> int:
    """Return index of matching ')' for '(' at open_idx, or len(src) if unclosed. Strict O(N)."""
    n = len(src)
    j = open_idx + 1
    depth = 1
    sub_q: str | None = None
    while j < n and depth > 0:
        sc = src[j]
        if sub_q:
            if sc == "\\" and sub_q == '"' and j + 1 < n:
                j += 2
                continue
            if sc == sub_q:
                sub_q = None
        else:
            if sc in ("'", '"', "`"):
                sub_q = sc
            elif sc == "(":
                depth += 1
            elif sc == ")":
                depth -= 1
                if depth == 0:
                    return j
        j += 1
    return n


def _scan_balanced_brace(src: str, open_idx: int) -> int:
    """Return index of matching '}' for '{' at open_idx, or len(src) if unclosed. Strict O(N)."""
    n = len(src)
    j = open_idx + 1
    depth = 1
    while j < n and depth > 0:
        sc = src[j]
        if sc in "\r\n":
            return n
        if sc == "{":
            depth += 1
        elif sc == "}":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return n


def _build_brace_matches(src: str) -> dict[int, int]:
    """Precompute matching '}' index for every '{' on the same line in strict O(N)."""
    matches: dict[int, int] = {}
    stack: list[int] = []
    for idx, ch in enumerate(src):
        if ch in "\r\n":
            stack.clear()
        elif ch == "{":
            stack.append(idx)
        elif ch == "}" and stack:
            matches[stack.pop()] = idx
    return matches


def _is_english_apostrophe(src: str, quote_idx: int, prefix_word: str) -> bool:
    """Return True only for English contractions/possessives like Don't / it's / you're (never -o'...' or -i'...')."""
    if not prefix_word or not (prefix_word.isascii() and prefix_word.isalpha()):
        return False
    n = len(src)
    j = quote_idx + 1
    lim = min(n, j + 3)
    while j < lim and src[j].isascii() and src[j].isalpha():
        j += 1
    suffix = src[quote_idx + 1:j].lower()
    if suffix not in _EN_CONTRACTIONS:
        return False
    return j >= n or not (src[j].isascii() and src[j].isalnum())


def _build_paren_matches(src: str) -> dict[int, int]:
    """Precompute matching ')' index for '(' (including $(...) inside double quotes) in strict O(N)."""
    matches: dict[int, int] = {}
    stack: list[tuple[int, str | None]] = []
    n = len(src)
    i = 0
    q: str | None = None
    while i < n:
        ch = src[i]
        if q:
            if ch == "\\" and q == '"' and i + 1 < n:
                i += 2
                continue
            if q == '"' and ch == "$" and i + 1 < n and src[i + 1] == "(":
                stack.append((i + 1, q))
                q = None
                i += 2
                continue
            if ch == q:
                q = None
        else:
            if ch == "\\" and i + 1 < n and src[i + 1] in _SHELL_ESCAPE_METACHARS:
                i += 2
                continue
            if ch in ("'", '"', "`"):
                if ch == "'":
                    w0 = i
                    while w0 > 0 and src[w0 - 1].isascii() and src[w0 - 1].isalpha():
                        w0 -= 1
                    before_word_ok = w0 == 0 or src[w0 - 1].isspace() or src[w0 - 1] in _CLAUSE_SEPS
                    if before_word_ok and _is_english_apostrophe(src, i, src[w0:i]):
                        i += 1
                        continue
                if ch == "`" and src.startswith("```", i):
                    while i < n and src[i] == "`":
                        i += 1
                    continue
                q = ch
            elif ch == "(":
                stack.append((i, None))
            elif ch == ")" and stack:
                open_idx, outer_q = stack.pop()
                matches[open_idx] = i
                q = outer_q
        i += 1
    return matches


def _redact_dynamic_exprs(text: str) -> str:
    """Replace $(...), `...`, ${{...}}, and ${VAR<op>...} tails so secrets never enter triggers."""
    if "$(" not in text and "${" not in text and "`" not in text:
        return text
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "`":
            end_bt = text.find("`", i + 1)
            out.append("$(...)")
            i = end_bt + 1 if end_bt != -1 else n
            continue
        if text[i] == "$" and i + 1 < n and text[i + 1] == "(":
            close_idx = _scan_balanced_paren(text, i + 1)
            out.append("$(...)")
            i = close_idx + 1 if close_idx < n else n
            continue
        if text.startswith("${{", i):
            close_idx = _scan_balanced_brace(text, i + 1)
            out.append("${{...}}")
            i = close_idx + 1 if close_idx < n else n
            continue
        if text[i] == "$" and i + 1 < n and text[i + 1] == "{":
            close_idx = _scan_balanced_brace(text, i + 1)
            j = i + 2
            while j < close_idx and text[j] in _VAR_NAME_CHARS:
                j += 1
            var_name = text[i + 2:j]
            out.append(f"${{{var_name}}}" if var_name else "${...}")
            i = close_idx + 1 if close_idx < n else n
            continue
        start = i
        i += 1
        while i < n and text[i] not in "$`":
            i += 1
        out.append(text[start:i])
    return "".join(out)


def _normalize_dynamic_exprs(text: str) -> str | None:
    """Validate and normalize $(...), `...`, ${{...}}, and ${VAR...} to '$_' in strict O(N); return None if malformed."""
    if "$(" not in text and "${" not in text and "`" not in text:
        return text
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "`":
            end_bt = text.find("`", i + 1)
            if end_bt == -1 or end_bt == i + 1:
                return None
            out.append("$_")
            i = end_bt + 1
            continue
        if text[i] == "$" and i + 1 < n and text[i + 1] == "(":
            close_idx = _scan_balanced_paren(text, i + 1)
            if close_idx >= n or close_idx <= i + 2:
                return None
            out.append("$_")
            i = close_idx + 1
            continue
        if text.startswith("${{", i):
            close_idx = _scan_balanced_brace(text, i + 1)
            if close_idx >= n or close_idx <= i + 3:
                return None
            out.append("$_")
            i = close_idx + 1
            continue
        if text[i] == "$" and i + 1 < n and text[i + 1] == "{":
            j = i + 2
            if j >= n or text[j] not in _VAR_NAME_CHARS:
                return None
            while j < n and text[j] in _VAR_NAME_CHARS:
                j += 1
            if j >= n:
                return None
            if text[j] == "}":
                out.append("$_")
                i = j + 1
                continue
            if text[j] not in _BRACE_OP_CHARS:
                return None
            close_idx = _scan_balanced_brace(text, i + 1)
            if close_idx >= n:
                return None
            out.append("$_")
            i = close_idx + 1
            continue
        start = i
        i += 1
        while i < n and text[i] not in "$`":
            i += 1
        out.append(text[start:i])
    return "".join(out)


def _trim_trailing_non_ascii(tok: str) -> str:
    """Trim trailing non-ASCII prose (e.g. 'deploy@prod执行检查') outside $(...) / ${...} in O(N)."""
    n = len(tok)
    i = 0
    while i < n:
        c = tok[i]
        if c == "$" and i + 1 < n and tok[i + 1] == "(":
            close_idx = _scan_balanced_paren(tok, i + 1)
            i = close_idx + 1 if close_idx < n else n
            continue
        if c == "$" and i + 1 < n and tok[i + 1] == "{":
            close_idx = _scan_balanced_brace(tok, i + 1)
            i = close_idx + 1 if close_idx < n else n
            continue
        if ord(c) > 127:
            return tok[:i]
        i += 1
    return tok


def _cmd_basename(tok: str, allow_diff_prefix: bool = False, allow_custom_path: bool = False) -> str:
    cleaned = _clean_shell_token(tok)
    if not cleaned or cleaned.startswith("--"):
        return ""
    if allow_diff_prefix:
        start = 0
        end = len(cleaned)
        while end - start > 1 and cleaned[start] in "@+-" and not (cleaned[start] == "-" and cleaned[start + 1] == "-"):
            start += 1
        if start:
            cleaned = cleaned[start:]
    if "/" in cleaned or "\\" in cleaned:
        parent, _, base = cleaned.replace("\\", "/").rpartition("/")
        base_l = base.lower()
        is_exe = base_l.endswith(".exe")
        if is_exe:
            base_l = base_l[:-4]
        if base_l not in _REMOTE_CMD_HINTS:
            return ""
        parent_l = parent.lower()
        if (
            allow_diff_prefix
            or allow_custom_path
            or is_exe
            or parent_l.endswith(("/bin", "/sbin", "/openssh"))
            or parent_l in ("bin", "sbin", "openssh")
        ):
            return base_l
        return ""
    sep_idx = -1
    for sep_ch in ("：", "、", "，", "。", "；", "！", "？"):
        pos = cleaned.rfind(sep_ch)
        if pos > sep_idx:
            sep_idx = pos
    if sep_idx != -1:
        cleaned = cleaned[sep_idx + 1:]
    if cleaned and ":" in cleaned:
        colon_pos = cleaned.rfind(":")
        if allow_diff_prefix or any(ord(c) > 127 for c in cleaned[:colon_pos]):
            cleaned = cleaned[colon_pos + 1:]
    if cleaned and ord(cleaned[0]) > 127:
        p = 0
        end = len(cleaned)
        while p < end and (ord(cleaned[p]) > 127 or cleaned[p] in ":["):
            p += 1
        if p < end:
            cleaned = cleaned[p:]
    cleaned = cleaned.strip("[]")
    if not cleaned:
        return ""
    base_l = cleaned.lower()
    if base_l.endswith(".exe"):
        base_l = base_l[:-4]
    return base_l if base_l in _REMOTE_CMD_HINTS else ""


def _redir_token_skip(tok: str) -> int:
    if _REDIR_SELF_RE.match(tok):
        return 1
    if _REDIR_TARGET_RE.match(tok):
        return 2
    return 0


def _is_valid_ipv6_with_optional_zone(val: str, require_multi_colon: bool = False) -> bool:
    addr, sep_pct, zone = val.partition("%")
    if not addr or len(addr) > 45 or not all(c in _BARE_IPV6_HEX_CHARS for c in addr):
        return False
    if require_multi_colon and addr.count(":") < 2:
        return False
    try:
        ipaddress.IPv6Address(addr)
    except ValueError:
        return False
    if sep_pct:
        return bool(zone) and all(c in _HOST_LITERAL_CHARS for c in zone)
    return True


def _is_valid_user_part(user: str) -> bool:
    user_name = user.split(":", 1)[0]
    if not user_name or "/" in user:
        return False
    if user_name.startswith("<") and user_name.endswith(">") and len(user_name) > 2:
        inner_u = user_name[1:-1]
        return bool(_USER_PART_RE.match(inner_u))
    if "\\" in user:
        norm_u = user.replace("\\\\", "\\")
        norm_name = user_name.replace("\\\\", "\\")
        if norm_u.count("\\") != 1 or "\\" not in norm_name:
            return False
        dom, acct = norm_name.split("\\", 1)
        return bool(dom and acct and _USER_PART_RE.match(dom) and _USER_PART_RE.match(acct))
    return bool(_USER_PART_RE.match(user_name))


def _split_user_host(val: str) -> tuple[str, str]:
    if "@" in val:
        user, host = val.rsplit("@", 1)
        if _is_valid_user_part(user):
            return user, host
    return "", val


def _is_valid_host_part(host: str, allow_bare_var: bool = False) -> bool:
    """Strict O(N) hostname / IPv6 / shell-var / command-sub host validator (zero regex backtracking)."""
    if not host:
        return False
    norm = _normalize_dynamic_exprs(host)
    if norm is None:
        return False
    if norm.startswith("["):
        return len(norm) > 2 and norm.endswith("]") and _is_valid_ipv6_with_optional_zone(norm[1:-1])
    if norm.count(":") >= 2 and "$" not in norm:
        return _is_valid_ipv6_with_optional_zone(norm, require_multi_colon=True)
    first = norm[0]
    if not (first.isascii() and (first.isalnum() or first == "_")) and first != "$":
        return False
    n = len(norm)
    i = 0
    saw_var = False
    saw_literal = False
    while i < n:
        c = norm[i]
        if c == "$":
            j = i + 1
            while j < n and norm[j] in _VAR_NAME_CHARS:
                j += 1
            if j == i + 1:
                return False
            i = j
            saw_var = True
            continue
        if c in _HOST_LITERAL_CHARS:
            saw_literal = True
            i += 1
            continue
        return False
    return saw_literal or (saw_var and allow_bare_var)


def _is_remote_host(tok: str, allow_bare_var: bool = False) -> bool:
    if not tok or tok.startswith(("/", "\\", "./", ".\\", "../", "..\\", "~")):
        return False
    norm = _normalize_dynamic_exprs(tok.rstrip("."))
    if not norm or norm.startswith(("/", "\\", "./", ".\\", "../", "..\\", "~")):
        return False
    user, host = _split_user_host(norm)
    if not host or host.startswith(("/", "\\", "./", ".\\", "../", "..\\", "~")):
        return False
    return _is_valid_host_part(host, allow_bare_var=allow_bare_var or bool(user))


def _extract_bracketed_ipv6_host(cleaned: str, require_colon_after: bool = False) -> tuple[str, str] | None:
    """Extract (user_prefix, '[ipv6]') ONLY when '[ipv6]' is a valid host field (never inside a path/query)."""
    head = _URL_AUTHORITY_END_RE.split(cleaned, maxsplit=1)[0]
    lbr = head.find("[")
    if lbr == -1:
        return None
    if lbr > 0 and head[lbr - 1] != "@":
        return None
    rbr = head.find("]", lbr)
    if rbr == -1:
        return None
    if "\\" in head[:lbr]:
        return None
    if not _is_valid_ipv6_with_optional_zone(head[lbr + 1:rbr]):
        return None
    after_rbr = cleaned[rbr + 1:]
    if require_colon_after:
        if not after_rbr.startswith(":"):
            return None
    elif after_rbr and not after_rbr.startswith(":"):
        return None
    user_part = ""
    if lbr > 0:
        prefix = head[:lbr - 1]
        norm_prefix = _normalize_dynamic_exprs(prefix)
        if not norm_prefix or not _is_valid_user_part(norm_prefix):
            return None
        if ":" in norm_prefix and not after_rbr.startswith(":"):
            return None
        user_part = prefix
    return user_part, head[lbr:rbr + 1]


def _split_host_colon_path(cleaned: str) -> tuple[str, str, str]:
    """Split at the first ':' outside ${...}, $(...), and `...` in O(N)."""
    n = len(cleaned)
    idx = 0
    while idx < n:
        ch = cleaned[idx]
        if ch == "`":
            end_bt = cleaned.find("`", idx + 1)
            idx = end_bt + 1 if end_bt != -1 else n
            continue
        if ch == "$" and idx + 1 < n and cleaned[idx + 1] == "(":
            close_idx = _scan_balanced_paren(cleaned, idx + 1)
            idx = close_idx + 1 if close_idx < n else n
            continue
        if ch == "$" and idx + 1 < n and cleaned[idx + 1] == "{":
            close_idx = _scan_balanced_brace(cleaned, idx + 1)
            idx = close_idx + 1 if close_idx < n else n
            continue
        if ch == ":":
            return cleaned[:idx], ":", cleaned[idx + 1:]
        idx += 1
    return cleaned, "", ""


def _sanitize_remote_trigger(cmd: str, target: str) -> str:
    """Return trigger label with URL credentials, remote paths, query strings, and dynamic expr bodies stripped."""
    cleaned = _redact_dynamic_exprs(_clean_shell_token(target))
    if cleaned.lower().startswith(_REMOTE_SCHEMES):
        scheme, rest = cleaned.split("://", 1)
        authority = _URL_AUTHORITY_END_RE.split(rest, maxsplit=1)[0]
        hostport = authority.rsplit("@", 1)[-1]
        if hostport.startswith("["):
            rbr = hostport.find("]")
            host = hostport[:rbr + 1] if rbr != -1 else hostport
        else:
            host = hostport.split(":", 1)[0]
        return f"{cmd} {scheme.lower()}://{host}"
    # 1. Bracketed IPv6 in host field ONLY (never matches @[...] inside remote paths/queries)
    ipv6_parts = _extract_bracketed_ipv6_host(cleaned, require_colon_after=False)
    if ipv6_parts is not None:
        user_part, host_part = ipv6_parts
        if user_part and ":" not in user_part:
            return f"{cmd} {user_part}@{host_part}"
        return f"{cmd} {host_part}"
    # 2. Bare IPv6 ONLY for commands that allow unbracketed IPv6 (never scp/rsync host:path or host::module)
    if cmd in ("ssh", "sftp"):
        bare_head = _URL_AUTHORITY_END_RE.split(cleaned, maxsplit=1)[0]
        if bare_head.count(":") >= 2 and _is_valid_ipv6_with_optional_zone(bare_head, require_multi_colon=True):
            return f"{cmd} {bare_head}"
    # 3. Determine host:path boundary BEFORE userinfo splitting so '@' in remote filenames never leaks
    left, sep, right = _split_host_colon_path(cleaned)
    if not sep:
        host_only = _URL_AUTHORITY_END_RE.split(cleaned, maxsplit=1)[0]
        return f"{cmd} {host_only}"
    if cmd == "ssh" and "@" not in left and "/" not in left and "@" in right:
        right_before_sep = _URL_AUTHORITY_END_RE.split(right, maxsplit=1)[0]
        if "@" in right_before_sep:
            _, after_at = right_before_sep.rsplit("@", 1)
            host_only, _, _ = _split_host_colon_path(after_at)
            host_only = _URL_AUTHORITY_END_RE.split(host_only, maxsplit=1)[0]
            return f"{cmd} {host_only}"
    host_only = _URL_AUTHORITY_END_RE.split(left, maxsplit=1)[0]
    return f"{cmd} {host_only}"


def _is_remote_transfer_operand(arg: str) -> bool:
    cleaned = _clean_shell_token(arg)
    if not cleaned:
        return False
    lower = cleaned.lower()
    if lower.startswith(_REMOTE_SCHEMES):
        return True
    if cleaned.startswith(("/", "\\", "./", ".\\", "../", "..\\", "~/", "~\\")):
        return False
    if _extract_bracketed_ipv6_host(cleaned, require_colon_after=True) is not None:
        return True
    host_tok, sep, rest = _split_host_colon_path(cleaned)
    if not sep:
        return False
    norm_host = _normalize_dynamic_exprs(host_tok)
    if not norm_host or "/" in norm_host:
        return False
    if "\\" in norm_host:
        u_part, h_part = _split_user_host(norm_host)
        if not u_part or "\\" in h_part:
            return False
    if rest.startswith("//") and "@" not in norm_host and norm_host.lower() in _NON_REMOTE_URL_SCHEMES:
        return False
    if len(norm_host) == 1 and (rest.startswith("\\") or (norm_host.isupper() and rest.startswith("/"))):
        return False
    if _ISO_TS_PREFIX_RE.match(norm_host):
        return False
    return _is_remote_host(host_tok, allow_bare_var=True)


def _parse_ssh_host_opt(opt_val: str) -> tuple[str, str] | None:
    """Parse 'ProxyJump[=| ]<val>' or 'HostName[=| ]<val>' in strict O(N) with zero regex backtracking."""
    s = _clean_shell_token(opt_val).strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith("proxyjump"):
        key_len = 9
    elif low.startswith("hostname"):
        key_len = 8
    else:
        return None
    key = s[:key_len]
    rest = s[key_len:]
    if not rest or "\n" in rest or "\r" in rest:
        return None
    if rest[0] == "=":
        val = rest[1:].strip()
    elif rest[0] in " \t":
        rest_l = rest.lstrip(" \t")
        val = rest_l[1:].strip() if rest_l.startswith("=") else rest_l.strip()
    else:
        return None
    if not val:
        return None
    return key, val


def _check_jump_spec(spec: str) -> str | None:
    safe_spec = _redact_dynamic_exprs(spec)
    for item in safe_spec.split(","):
        cleaned = _clean_shell_token(item)
        if not cleaned or cleaned.lower() == "none":
            continue
        if cleaned.startswith("[") or "@" in cleaned and cleaned.rsplit("@", 1)[1].startswith("["):
            candidate = cleaned.rsplit("]:", 1)[0] + "]" if "]:" in cleaned else cleaned
        elif cleaned.count(":") == 1:
            candidate = cleaned.split(":", 1)[0]
        else:
            candidate = cleaned
        if _is_remote_host(candidate, allow_bare_var=True):
            return cleaned
    return None


def _extract_cmd_subs(inner: str) -> list[str]:
    """Extract only $(...) and `...` sub-expressions containing remote cmd hints in strict O(N)."""
    subs: list[str] = []
    n = len(inner)
    p_matches = _build_paren_matches(inner) if "$(" in inner else {}
    i = 0
    while i < n:
        c = inner[i]
        if c == "$" and i + 1 < n and inner[i + 1] == "(":
            close_idx = p_matches.get(i + 1)
            if close_idx is not None:
                body = inner[i + 2:close_idx]
                if any(h in body.lower() for h in _REMOTE_CMD_HINTS):
                    subs.append(body)
                i = close_idx + 1
                continue
            i += 2
            continue
        if c == "`":
            end_bt = inner.find("`", i + 1)
            if end_bt != -1:
                body = inner[i + 1:end_bt]
                if any(h in body.lower() for h in _REMOTE_CMD_HINTS):
                    subs.append(body)
                i = end_bt + 1
                continue
            break
        i += 1
    return subs


def _tokenize_shell_segments(text: str, _depth: int = 0) -> list[list[tuple[str, bool]]]:
    """True O(N) index-based shell segment tokenizer (returns (token, was_quoted) pairs)."""
    src = _LINE_CONT_RE.sub(" ", text)
    n = len(src)
    brace_matches = _build_brace_matches(src) if "${" in src else {}
    paren_matches = _build_paren_matches(src) if ("$(" in src or "<(" in src or ">(" in src) else {}
    segments: list[list[tuple[str, bool]]] = []
    cur_seg: list[tuple[str, bool]] = []
    seg_in_remote_cmd = False
    seg_in_sshpass = False
    extra_sub: list[str] = []
    i = 0
    while i < n:
        ch = src[i]
        if ch.isspace() and ch not in "\r\n":
            i += 1
            continue
        if ch == "#":
            # Terminate current command args at '#' without skipping comment text (comments may still contain remote hosts).
            if cur_seg:
                segments.append(cur_seg)
                cur_seg = []
                seg_in_remote_cmd = False
                seg_in_sshpass = False
            while i < n and src[i] == "#":
                i += 1
            continue
        if ch in _CLAUSE_SEPS and not (ch == "&" and i + 1 < n and src[i + 1] == ">"):
            if cur_seg:
                segments.append(cur_seg)
                cur_seg = []
                seg_in_remote_cmd = False
                seg_in_sshpass = False
            i += 1
            continue
        if ch == "`" and src.startswith("```", i):
            if cur_seg:
                segments.append(cur_seg)
                cur_seg = []
                seg_in_remote_cmd = False
                seg_in_sshpass = False
            while i < n and src[i] == "`":
                i += 1
            continue
        parts: list[str] = []
        had_quotes = False
        prev_tok_clean = _clean_shell_token(cur_seg[-1][0]) if (cur_seg and len(cur_seg[-1][0]) <= 32) else ""
        prev_is_filter = seg_in_remote_cmd and prev_tok_clean in _FILTER_VALUE_FLAGS
        prev_is_secret_arg = (
            seg_in_sshpass
            and len(prev_tok_clean) >= 2
            and prev_tok_clean.startswith("-")
            and not prev_tok_clean.startswith("--")
            and prev_tok_clean[-1] in ("p", "P")
        )
        while i < n:
            c = src[i]
            if c.isspace() and c not in "\r\n":
                break
            if c == "`" and src.startswith("```", i):
                break
            if c == "&" and i + 1 < n and src[i + 1] == ">":
                if parts or had_quotes:
                    break
                if i + 2 < n and src[i + 2] == ">":
                    parts.append("&>>")
                    i += 3
                else:
                    parts.append("&>")
                    i += 2
                break
            if c in _CLAUSE_SEPS:
                break
            if c in ("$", "<", ">") and i + 1 < n and src[i + 1] == "(":
                close_idx = paren_matches.get(i + 1)
                if close_idx is not None:
                    inner_sub = src[i + 2:close_idx]
                    if _depth < 4 and any(h in inner_sub.lower() for h in _REMOTE_CMD_HINTS):
                        extra_sub.append(inner_sub)
                    parts.append(src[i:close_idx + 1])
                    i = close_idx + 1
                    continue
                parts.append(src[i:i + 2])
                i += 2
                break
            if c == "$" and i + 1 < n and src[i + 1] == "{":
                close_idx = brace_matches.get(i + 1)
                if close_idx is not None:
                    inner_brace = src[i + 2:close_idx]
                    if _depth < 4 and any(h in inner_brace.lower() for h in _REMOTE_CMD_HINTS):
                        extra_sub.append(inner_brace)
                    parts.append(src[i:close_idx + 1])
                    i = close_idx + 1
                    continue
                parts.append("${")
                i += 2
                continue
            if c in "<>":
                if c == "<" and not parts and not had_quotes and i + 1 < n and src[i + 1].isascii() and (src[i + 1].isalpha() or src[i + 1] == "_"):
                    # Doc/prompt placeholder like '<key>' (must end at boundary) or HTML tag like '<code>';
                    # never swallows chained shell redirections such as '<script.sh>output.log'.
                    p = i + 1
                    lim = min(n, i + 66)
                    while p < lim and src[p] in _PLACEHOLDER_CHARS:
                        p += 1
                    if p < lim and src[p] == ">":
                        tag_body = src[i + 1:p].lower()
                        if p + 1 < n and src[p + 1] == "@":
                            # Username placeholder glued to real host: <user>@prod.example.org
                            parts.append(src[i:p + 1])
                            i = p + 1
                            continue
                        after_gt = p + 1 >= n or src[p + 1].isspace() or src[p + 1] in _CLAUSE_SEPS
                        if after_gt or tag_body in _HTML_INLINE_TAGS:
                            parts.append(src[i:p + 1])
                            i = p + 1
                            break
                prefix = "".join(parts)
                if (parts or had_quotes) and not prefix.isdigit():
                    break
                if c == "<":
                    if src.startswith("<<-", i):
                        parts.append("<<-")
                        i += 3
                    elif src.startswith("<<<", i):
                        parts.append("<<<")
                        i += 3
                    elif src.startswith("<<", i) or src.startswith("<>", i):
                        parts.append(src[i:i + 2])
                        i += 2
                    elif src.startswith("<&", i):
                        parts.append("<&")
                        i += 2
                        if i < n and src[i] == "-":
                            parts.append("-")
                            i += 1
                        else:
                            d0 = i
                            while i < n and src[i].isdigit():
                                i += 1
                            if i > d0:
                                parts.append(src[d0:i])
                    else:
                        parts.append("<")
                        i += 1
                else:
                    if src.startswith(">>", i):
                        parts.append(">>")
                        i += 2
                    elif src.startswith(">&", i):
                        parts.append(">&")
                        i += 2
                        if i < n and src[i] == "-":
                            parts.append("-")
                            i += 1
                        else:
                            d0 = i
                            while i < n and src[i].isdigit():
                                i += 1
                            if i > d0:
                                parts.append(src[d0:i])
                    else:
                        parts.append(">")
                        i += 1
                break
            if c in ("'", '"', "`"):
                if c == "'" and not had_quotes and len(parts) == 1 and _is_english_apostrophe(src, i, parts[0]):
                    parts.append("'")
                    i += 1
                    continue
                had_quotes = True
                q = c
                i += 1
                q_parts: list[str] = []
                seg_start = i
                while i < n and src[i] != q:
                    if q == '"' and src[i] == "$" and i + 1 < n and src[i + 1] == "(":
                        close_idx = paren_matches.get(i + 1)
                        if close_idx is not None:
                            i = close_idx + 1
                            continue
                    if src[i] == "\\" and q == '"' and i + 1 < n and src[i + 1] in ('"', "\\", "`", "$"):
                        if i > seg_start:
                            q_parts.append(src[seg_start:i])
                        q_parts.append(src[i + 1])
                        i += 2
                        seg_start = i
                        continue
                    i += 1
                if i > seg_start:
                    q_parts.append(src[seg_start:i])
                closed_q = i < n and src[i] == q
                if closed_q:
                    i += 1
                inner = "".join(q_parts)
                embedded_bt = (
                    q == "`"
                    and closed_q
                    and bool(inner)
                    and (
                        bool(parts)
                        or seg_in_remote_cmd
                        or (i < n and not src[i].isspace() and src[i] not in _CLAUSE_SEPS)
                    )
                )
                parts.append(f"$({inner})" if embedded_bt else inner)
                if _depth < 4 and any(ch_w.isspace() for ch_w in inner) and any(h in inner.lower() for h in _REMOTE_CMD_HINTS):
                    stripped_in = inner.lstrip()
                    first_word = stripped_in.split(None, 1)[0] if stripped_in else ""
                    is_local_path_q = (
                        seg_in_remote_cmd
                        and ("/" in first_word or "\\" in first_word)
                        and not stripped_in.lower().startswith(("/usr/bin/", "/bin/", "/usr/local/bin/", "/sbin/"))
                    )
                    prefix_flag = parts[0].split("=", 1)[0] if len(parts) == 2 and len(parts[0]) <= 20 else ""
                    is_filter_arg = prev_is_filter or (seg_in_remote_cmd and prefix_flag in _FILTER_VALUE_FLAGS)
                    is_secret_env = (
                        len(parts) == 2
                        and len(parts[0]) <= 64
                        and parts[0].endswith("=")
                        and any(k in parts[0].upper() for k in _SECRET_ENV_HINTS)
                    )
                    is_attached_sshpass_p = (
                        seg_in_sshpass
                        and len(parts) == 2
                        and len(parts[0]) >= 2
                        and parts[0].startswith("-")
                        and not parts[0].startswith("--")
                        and parts[0][-1] in ("p", "P")
                    )
                    is_secret_arg = prev_is_secret_arg or is_attached_sshpass_p or is_secret_env
                    is_attached_remote = (
                        seg_in_remote_cmd
                        and len(parts) >= 2
                        and len(parts[0]) <= 256
                        and _is_remote_transfer_operand(parts[0])
                    )
                    is_remote_path_arg = is_attached_remote or (
                        seg_in_remote_cmd and not first_word.endswith(":") and _is_remote_transfer_operand(first_word)
                    )
                    if q == "`" or stripped_in.lower().startswith("proxycommand"):
                        extra_sub.append(inner)
                    elif is_local_path_q or is_filter_arg or is_remote_path_arg or is_secret_arg:
                        # Only inspect embedded $(...) / `...` command substitutions inside path/filter/password args,
                        # never re-parse the remote filename or password itself as a standalone command.
                        if q == '"' and ("$(" in inner or "`" in inner):
                            extra_sub.extend(_extract_cmd_subs(inner))
                    else:
                        # Expand JSON-escaped whitespace (\n, \r, \t) in non-path double-quoted strings (e.g., decide JSON).
                        sub_text = inner
                        if q == '"' and "\\" in sub_text and not (len(stripped_in) >= 3 and stripped_in[1:3] == ":\\"):
                            sub_text = sub_text.replace("\\n", "\n").replace("\\r", "\r").replace("\\t", "\t")
                        extra_sub.append(sub_text)
                continue
            if c == "\\":
                if i + 1 < n and src[i + 1] in _SHELL_ESCAPE_METACHARS:
                    parts.append(src[i + 1])
                    i += 2
                else:
                    parts.append("\\")
                    i += 1
                continue
            start = i
            while (
                i < n
                and not src[i].isspace()
                and src[i] not in "\\'\"`<>"
                and src[i] not in _CLAUSE_SEPS
                and not (src[i] == "$" and i + 1 < n and src[i + 1] in ("(", "{"))
            ):
                i += 1
            if i == start:
                parts.append(src[i])
                i += 1
            else:
                parts.append(src[start:i])
        tok = "".join(parts)
        if tok or had_quotes:
            if not had_quotes:
                if not seg_in_remote_cmd and _cmd_basename(tok, allow_diff_prefix=(not cur_seg), allow_custom_path=True) in _REMOTE_CMD_HINTS:
                    seg_in_remote_cmd = True
                    seg_in_sshpass = False
                elif not seg_in_remote_cmd and not seg_in_sshpass and len(tok) <= 256:
                    tok_base = _clean_shell_token(tok).replace("\\", "/").rsplit("/", 1)[-1].lower()
                    if tok_base in ("sshpass", "sshpass.exe"):
                        seg_in_sshpass = True
            cur_seg.append((tok, had_quotes))
    if cur_seg:
        segments.append(cur_seg)
    for inner in extra_sub:
        segments.extend(_tokenize_shell_segments(inner, _depth + 1))
    return segments


def _detect_remote_shell_commands(combined: str) -> list[str]:
    """Strict O(N) single-pass parser for remote ssh/sftp/scp/rsync commands."""
    lower_all = combined.lower()
    if not any(h in lower_all for h in _REMOTE_CMD_HINTS):
        return []
    hits: list[str] = []
    for raw_tokens in _tokenize_shell_segments(combined):
        # Strip shell redirections before option/operand parsing (matches POSIX shell argv order)
        tokens: list[str] = []
        token_quoted: list[bool] = []
        k_tok = 0
        raw_len = len(raw_tokens)
        while k_tok < raw_len:
            raw_t, raw_q = raw_tokens[k_tok]
            rskip = 0 if raw_q else _redir_token_skip(raw_t)
            if rskip:
                if (
                    rskip == 2
                    and raw_t == ">"
                    and not tokens
                    and k_tok + 1 < raw_len
                    and (
                        raw_tokens[k_tok + 1][0] == ">"
                        or _cmd_basename(raw_tokens[k_tok + 1][0], allow_diff_prefix=True) in _REMOTE_CMD_HINTS
                    )
                ):
                    k_tok += 1
                    continue
                k_tok += rskip
                continue
            tokens.append(raw_t)
            token_quoted.append(raw_q)
            k_tok += 1
        n = len(tokens)
        idx = 0
        at_cmd_pos = True
        cur_wrapper: str | None = None
        wrapper_skip_pos = 0
        while idx < n:
            if token_quoted[idx]:
                # Quoted single tokens like `grep -w 'ssh' README.md` or "Check `ssh` version" are string literals,
                # unless placed at command position with an explicit remote host (@ or ://).
                cmd = ""
                if (at_cmd_pos or cur_wrapper is not None) and idx + 1 < n:
                    cand = _cmd_basename(tokens[idx], allow_diff_prefix=(idx == 0), allow_custom_path=True)
                    nxt_c = _clean_shell_token(tokens[idx + 1])
                    if cand in _REMOTE_CMD_HINTS and ("@" in nxt_c or "://" in nxt_c):
                        cmd = cand
            else:
                cmd = _cmd_basename(tokens[idx], allow_diff_prefix=(idx == 0), allow_custom_path=(at_cmd_pos or cur_wrapper is not None))
            if cmd in ("ssh", "sftp"):
                vflags = _SSH_VALUE_FLAGS if cmd == "ssh" else _SFTP_VALUE_FLAGS
                j = idx + 1
                end_opts = False
                while j < n:
                    tok = _clean_shell_token(tokens[j])
                    if not tok:
                        j += 1
                        continue
                    if not end_opts and tok == "--":
                        end_opts = True
                        j += 1
                        continue
                    if not end_opts and tok.startswith("-") and len(tok) > 1:
                        if not tok.startswith("--"):
                            consumed_next = False
                            for k in range(1, len(tok)):
                                fl = tok[k]
                                if fl in vflags:
                                    opt_val = tok[k + 1:] if k + 1 < len(tok) else (tokens[j + 1] if j + 1 < n else "")
                                    if k + 1 == len(tok):
                                        consumed_next = True
                                    if fl == "J":
                                        jump = _check_jump_spec(opt_val)
                                        if jump:
                                            hits.append(_sanitize_remote_trigger(f"{cmd} -J", jump))
                                    elif fl == "o":
                                        parsed_opt = _parse_ssh_host_opt(opt_val)
                                        if parsed_opt:
                                            jump = _check_jump_spec(parsed_opt[1])
                                            if jump:
                                                hits.append(_sanitize_remote_trigger(f"{cmd} {parsed_opt[0]}", jump))
                                    break
                            j += 2 if consumed_next else 1
                            continue
                        j += 1
                        continue
                    if tok in _PASSTHROUGH_EXPANSIONS or (tok.startswith("${") and tok.endswith(("[@]}", "[*]}"))):
                        j += 1
                        continue
                    trimmed_tok = _clean_shell_token(_trim_trailing_non_ascii(tok))
                    ssh_target = trimmed_tok[:-1] if cmd == "ssh" and trimmed_tok.endswith(":") and not trimmed_tok.endswith("::") else trimmed_tok
                    if ssh_target.lower().startswith(("ssh://", "sftp://")) or _is_remote_host(ssh_target, allow_bare_var=True):
                        hits.append(_sanitize_remote_trigger(cmd, ssh_target))
                    elif _is_remote_transfer_operand(tok):
                        hits.append(_sanitize_remote_trigger(cmd, tok))
                    break
                idx = j + 1
                at_cmd_pos = False
                cur_wrapper = None
                wrapper_skip_pos = 0
                continue
            if cmd in ("scp", "rsync"):
                j = idx + 1
                end_opts = False
                pos_count = 0
                saw_sentence_end = False
                while j < n:
                    tok = _clean_shell_token(tokens[j])
                    if not tok:
                        j += 1
                        continue
                    if not end_opts and tok == "--":
                        end_opts = True
                        j += 1
                        continue
                    if not end_opts and tok.startswith("-") and len(tok) > 1:
                        if cmd == "rsync":
                            if tok == "--rsh":
                                if j + 1 < n and _SSH_WORD_RE.search(_clean_shell_token(tokens[j + 1])):
                                    hits.append("rsync --rsh ssh")
                                j += 2
                                continue
                            if tok.startswith("--rsh="):
                                if _SSH_WORD_RE.search(tok.split("=", 1)[1]):
                                    hits.append("rsync --rsh=ssh")
                                j += 1
                                continue
                            if tok in _RSYNC_LONG_VALUE_FLAGS:
                                j += 2
                                continue
                            if not tok.startswith("--"):
                                consumed_next = False
                                for k in range(1, len(tok)):
                                    fl = tok[k]
                                    if fl in _RSYNC_SHORT_VALUE_FLAGS:
                                        opt_val = tok[k + 1:] if k + 1 < len(tok) else (tokens[j + 1] if j + 1 < n else "")
                                        if k + 1 == len(tok):
                                            consumed_next = True
                                        if fl == "e" and _SSH_WORD_RE.search(_clean_shell_token(opt_val)):
                                            hits.append("rsync -e ssh")
                                        break
                                j += 2 if consumed_next else 1
                                continue
                        else:
                            if not tok.startswith("--"):
                                consumed_next = False
                                for k in range(1, len(tok)):
                                    fl = tok[k]
                                    if fl in _SCP_VALUE_FLAGS:
                                        opt_val = tok[k + 1:] if k + 1 < len(tok) else (tokens[j + 1] if j + 1 < n else "")
                                        if k + 1 == len(tok):
                                            consumed_next = True
                                        if fl == "J":
                                            jump = _check_jump_spec(opt_val)
                                            if jump:
                                                hits.append(_sanitize_remote_trigger("scp -J", jump))
                                        elif fl == "o":
                                            parsed_opt = _parse_ssh_host_opt(opt_val)
                                            if parsed_opt:
                                                jump = _check_jump_spec(parsed_opt[1])
                                                if jump:
                                                    hits.append(_sanitize_remote_trigger(f"scp {parsed_opt[0]}", jump))
                                        break
                                j += 2 if consumed_next else 1
                                continue
                        j += 1
                        continue
                    if saw_sentence_end and len(tok) >= 2 and tok[0].isupper():
                        if tok.endswith(":") and "@" not in tok and len(tok) >= 3 and tok[1:-1].islower() and j + 1 < n and not tokens[j + 1].startswith("-"):
                            break
                        if tok[1:].islower() and j + 1 < n and tokens[j + 1].endswith(":") and "@" not in tokens[j + 1]:
                            break
                    if _is_remote_transfer_operand(tok):
                        hits.append(_sanitize_remote_trigger(cmd, tok))
                    else:
                        nested_cmd = "" if token_quoted[j] else _cmd_basename(tokens[j])
                        if nested_cmd in _REMOTE_CMD_HINTS:
                            if nested_cmd in ("scp", "rsync"):
                                if pos_count >= 2:
                                    break
                            elif j + 1 < n:
                                nxt_tok = _clean_shell_token(tokens[j + 1])
                                if not _is_remote_transfer_operand(nxt_tok):
                                    prev_conj = j > idx + 1 and _clean_shell_token(tokens[j - 1]).lower() in _PROSE_CONJUNCTIONS
                                    nxt_trimmed = _clean_shell_token(_trim_trailing_non_ascii(nxt_tok))
                                    nxt_is_host = (
                                        nxt_trimmed.lower().startswith(("ssh://", "sftp://"))
                                        or _is_remote_host(nxt_trimmed, allow_bare_var=True)
                                    )
                                    nxt_explicit = (
                                        nxt_trimmed.lower().startswith(("ssh://", "sftp://"))
                                        or ("@" in nxt_trimmed and _is_remote_host(nxt_trimmed, allow_bare_var=True))
                                    )
                                    nxt_is_flag = nxt_tok.startswith("-") and len(nxt_tok) > 1
                                    if (pos_count >= 2 and (nxt_is_host or nxt_is_flag)) or (prev_conj and (nxt_is_host or nxt_is_flag)) or nxt_explicit:
                                        break
                    pos_count += 1
                    if pos_count >= 2 and tokens[j].endswith((".", ",", "?", "!", "，", "。", "；")):
                        raw_op = tokens[j]
                        if raw_op in (".", "..") or raw_op.endswith(("/.", "\\.")):
                            saw_sentence_end = True
                        else:
                            j += 1
                            break
                    j += 1
                idx = j
                at_cmd_pos = False
                cur_wrapper = None
                wrapper_skip_pos = 0
                continue
            raw_cur = _clean_shell_token(tokens[idx])
            cur_l = raw_cur.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if cur_l.endswith(".exe"):
                cur_l = cur_l[:-4]
            if at_cmd_pos and cur_l in _PROMPT_PREFIXES:
                idx += 1
                continue
            if cur_l in _SHELL_WRAPPER_VALUE_FLAGS:
                cur_wrapper = cur_l
                wrapper_skip_pos = 1 if cur_l == "timeout" else 0
                at_cmd_pos = True
                idx += 1
                continue
            if (at_cmd_pos or cur_wrapper is not None) and _ENV_ASSIGN_RE.match(raw_cur):
                idx += 1
                continue
            if cur_wrapper is not None:
                if raw_cur == "--":
                    idx += 1
                    continue
                if raw_cur.startswith("-") and len(raw_cur) > 1:
                    val_flags = _SHELL_WRAPPER_VALUE_FLAGS[cur_wrapper]
                    takes_val = raw_cur in val_flags or (not raw_cur.startswith("--") and f"-{raw_cur[-1]}" in val_flags)
                    idx += 2 if takes_val else 1
                    continue
                if wrapper_skip_pos > 0:
                    wrapper_skip_pos -= 1
                    idx += 1
                    continue
                cur_wrapper = None
                at_cmd_pos = False
                idx += 1
                continue
            at_cmd_pos = False
            idx += 1
    return hits


def _isolation_patterns() -> tuple[str, ...]:
    path = _env_str("CCG_ISOLATION_PATTERNS_FILE")
    if not path:
        return CN_RESTRICTED_PATTERNS
    extra = []
    for lineno, line in enumerate(Path(path).expanduser().read_text(encoding="utf-8").splitlines(), 1):
        pattern = line.strip()
        if not pattern or pattern.startswith("#"):
            continue
        try:
            re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid isolation pattern at {path}:{lineno}: {exc}") from exc
        extra.append(pattern)
    return (*CN_RESTRICTED_PATTERNS, *extra)


def _detect_cn_restricted_context(
    *texts: str | None, patterns: tuple[str, ...] = CN_RESTRICTED_PATTERNS,
) -> list[str]:
    """Return deduplicated list of CN-server/IP/SSH isolation triggers for Claude Code CLI."""
    combined = "\n".join(t for t in texts if t)
    if not combined.strip():
        return []
    hits: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        key = tok.lower()
        if tok and key not in seen and len(hits) < 12:
            seen.add(key)
            hits.append(tok)

    for m in _IPV4_RE.finditer(combined):
        ip = m.group(1)
        if ip in _LOOPBACK_OR_SPECIAL_IPS:
            continue
        octets = ip.split(".")
        if all(0 <= int(o) <= 255 for o in octets):
            _add(f"ip:{ip}")

    for pat in patterns:
        for m in re.finditer(pat, combined, flags=re.IGNORECASE):
            _add(m.group(0).strip())
            if len(hits) >= 12:
                return hits
    for remote_hit in _detect_remote_shell_commands(combined):
        _add(remote_hit)
        if len(hits) >= 12:
            return hits
    return hits


def _check_claude_isolation_policy(
    workdir: Path,
    *extra_texts: str | None,
    force_isolate: bool = False,
    policy: str | None = None,
    sanitized_consult: bool = False,
) -> tuple[bool, list[str]]:
    """Apply the optional Claude CLI infrastructure isolation guard."""
    triggers: list[str] = []
    if force_isolate or policy == "isolate":
        triggers.append("flag:--isolate-claude")

    _, state = _try_load_state(workdir)
    effective_policy = policy or CLAUDE_ISOLATION_GUARD
    locked = policy != "redact" and state and (
        state.get("claude_cli_isolated") or state.get("cn_gemini_only")
    )
    if effective_policy != "on":
        if locked:
            triggers.append("workflow_state:claude_cli_isolated")
        return bool(triggers), triggers

    # When enabled, scan the prompt even in --sanitized-consult mode.
    patterns = _isolation_patterns()
    for hit in _detect_cn_restricted_context(*extra_texts, patterns=patterns):
        if hit not in triggers:
            triggers.append(hit)

    if sanitized_consult:
        return bool(triggers), [_mask_emails(t) for t in triggers]

    state_goal = None
    if state is not None:
        if locked:
            triggers.append("workflow_state:claude_cli_isolated")
        for t in state.get("cn_policy_triggers") or []:
            if t not in triggers:
                triggers.append(str(t))
        state_goal = state.get("goal")

    plan_excerpt = None
    plan_path = workdir / ".ccg" / "plan.md"
    if plan_path.exists():
        try:
            plan_excerpt = plan_path.read_text(encoding="utf-8", errors="ignore")[:8000]
        except OSError:
            plan_excerpt = None

    for hit in _detect_cn_restricted_context(str(workdir), state_goal, plan_excerpt, patterns=patterns):
        if hit not in triggers:
            triggers.append(hit)
    return bool(triggers), [_mask_emails(t) for t in triggers]


def _emit_claude_isolation_block(
    *,
    workdir: Path,
    ccg_dir: Path,
    task_id: str,
    sandbox: str,
    prompt: str,
    triggers: list[str],
    info: dict,
    recommended_model: str = DEFAULT_CARBON_MODEL,
    snapshot: dict | None = None,
) -> int:
    """Block Claude Code CLI and hand the brief to an available handler."""
    antigravity = info["harness"] == "antigravity"
    if not antigravity:
        recommended_model = "host"
    handler = "Gemini" if antigravity else "the host"
    handler_note = " (Antigravity Gemini handles CN/IP/SSH directly; Codex CLI remains allowed)" if antigravity else ""
    safe_id = sanitize_id(task_id)
    handoff_path = ccg_dir / "tasks" / f"{safe_id}_gemini_isolated_prompt.md"
    handoff_md = "\n".join(
        [
            f"# {handler.title()} Isolation Handoff Brief (Claude CLI Guard): `{task_id}`",
            "",
            "- **Blocked Engine**: `claude-cli` (Claude Code CLI must NEVER see IP addresses, SSH targets, or CN servers/services)",
            f"- **Recommended Handler**: `{recommended_model}`{handler_note}",
            f"- **Workdir**: `{workdir}`",
            f"- **Sandbox Policy**: `{sandbox}`",
            f"- **Policy Triggers**: `{', '.join(triggers)}`",
            "",
            "## Next Steps",
            f"1. Execute all CN-server / IP / SSH / domestic-cloud operations directly with {handler}.",
            "2. If architectural/code advice from Claude CLI is still needed afterward, strip ALL IPs, hosts, domains, and CN references into a pure abstract technical question and run `claude-exec --sanitized-consult --sandbox read-only --workdir /tmp`.",
            "",
            "## Original Task Prompt",
            prompt.strip(),
            "",
        ]
    )
    handoff_path.write_text(handoff_md, encoding="utf-8")

    def record(state):
        ts = now_iso()
        state["claude_cli_isolated"] = True
        state["cn_policy_triggers"] = triggers
        if state.get("lead_model") == DEFAULT_CLAUDE_CLI_ENGINE:
            state["lead_model"] = DEFAULT_CARBON_MODEL if antigravity else "host"
        state.setdefault("notes", []).append(
            f"[{ts}] [Claude Isolation Guard] Blocked `claude-cli` ({task_id}); use {handler} for CN/IP/SSH ops. Triggers: {', '.join(triggers[:5])}"
        )
    saved = _update_workflow(workdir, snapshot, record)
    out = {
        **info,
        **_state_result(saved),
        "reason": "policy_blocked",
        "claude_isolation_blocked": True,
        "blocked_engine": "claude-cli",
        "codex_cli_allowed": True,
        "recommended_model": recommended_model,
        "triggers": triggers,
        "handoff_prompt_file": str(handoff_path),
        "action": "HANDLE_CN_OR_IP_WITH_GEMINI_AND_SANITIZE_BEFORE_CLAUDE" if antigravity else "FALLBACK_TO_HOST",
    }
    return _emit(_result(EXIT_CN_POLICY_GEMINI_ONLY, **out), EXIT_CN_POLICY_GEMINI_ONLY)

QUOTA_ERROR_PATTERNS = (
    r"\busage_limit_reached\b",
    r"\brate_limit_exceeded\b",
    r"\brate_limit_error\b",
    r"\boverloaded_error\b",
    r"\binsufficient_quota\b",
    r"\bquota_exceeded\b",
    r"\bbilling_hard_limit_reached\b",
    r"\bplan_limit_reached\b",
    r"hit your (?:chatgpt |codex |claude |5-hour |weekly |session )?usage limit",
    r"hit your (?:claude |5-hour |weekly |session )?limit",
    r"you['’]ve reached your .*limit",
    r"out of (?:extra )?usage",
    r"credit balance is too low",
    r"exceeded your current quota",
    r"\bstatus[\"':\s]+(?:429|529)\b",
    r"\b429 too many requests\b",
)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def _effective_timeout(timeout: int | None) -> int | None:
    """Convert CLI --timeout seconds to subprocess timeout (<=0 means unlimited)."""
    if timeout is None or timeout <= 0:
        return None
    return timeout


def now_slug() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def sanitize_id(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip())
    cleaned = cleaned.strip("._-") or "task"
    if re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", cleaned.partition(".")[0]):
        cleaned = "_" + cleaned
    if cleaned != name:
        return f"{cleaned}-{hashlib.sha256(name.encode('utf-8')).hexdigest()[:12]}"
    return cleaned


def resolve_workdir(workdir_arg: str | None) -> Path:
    """Resolve workdir, avoiding writing .ccg inside the IDE installation folder."""
    raw = Path(workdir_arg).expanduser().resolve() if workdir_arg else Path.cwd().resolve()
    if IDE_INSTALL_DIR is not None and (raw == IDE_INSTALL_DIR or IDE_INSTALL_DIR in raw.parents):
        DEFAULT_SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
        return DEFAULT_SCRATCH_DIR
    return raw


def get_git_dir(workdir: Path) -> Path | None:
    """Return resolved .git directory if workdir is inside a Git repository."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(workdir), "rev-parse", "--git-dir"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    git_dir_str = proc.stdout.strip()
    if not git_dir_str:
        return None
    git_dir = Path(git_dir_str)
    if not git_dir.is_absolute():
        git_dir = (workdir / git_dir).resolve()
    return git_dir


def ensure_git_exclude(git_dir: Path, entry: str = ".ccg/") -> None:
    """Add entry to .git/info/exclude so .ccg never pollutes git status."""
    info_dir = git_dir / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    exclude_file = info_dir / "exclude"
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
    lines = [line.strip() for line in existing.splitlines()]
    if entry in lines or entry.rstrip("/") in lines:
        return
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    with exclude_file.open("a", encoding="utf-8") as fh:
        fh.write(f"{prefix}{entry}\n")


def ensure_ccg_dir(workdir: Path) -> Path:
    """Create .ccg directory hierarchy and hide it from git status if in a repo."""
    ccg_dir = workdir / ".ccg"
    (ccg_dir / "tasks").mkdir(parents=True, exist_ok=True)
    (ccg_dir / "reviews").mkdir(parents=True, exist_ok=True)
    (ccg_dir / "decisions").mkdir(parents=True, exist_ok=True)
    git_dir = get_git_dir(workdir)
    if git_dir is not None:
        ensure_git_exclude(git_dir, ".ccg/")
    return ccg_dir


CCG_ESCALATION_PROTOCOL_NOTE = """
## CCG User Escalation & BTW Protocol (MANDATORY)
- **Blocking Decision / Issue (STOP & ASK)**: If you hit requirement ambiguity, architecture/library trade-offs, destructive changes (deleting files, breaking API/schema contracts, data migrations), or blocking errors with multiple fix paths, DO NOT guess. Preserve your progress and end your response with a structured `<CCG_DECISION>` JSON block so {coordinator} and resume this exact session:
```
<CCG_DECISION>
{
  "summary": "One-sentence summary of the blocker or choice",
  "severity": "blocking",
  "questions": [
    {
      "question": "Clear question for the user",
      "options": ["(Recommended) Option A — pros/cons", "Option B — pros/cons"],
      "is_multi_select": false
    }
  ]
}
</CCG_DECISION>
```
- **Non-blocking Side Report (`[BTW]`)**: For minor warnings, reversible assumptions, or non-blocking anomalies, keep working and include a brief `<CCG_BTW>concise note</CCG_BTW>` block so the coordinator can relay it to the user and log it without stalling execution.
- **User-Facing Output Language (MANDATORY)**: Although internal prompts/instructions may be in English, ALL user-facing outputs—including `.ccg/plan.md`, `<CCG_DECISION>` (`summary`, `question`, `options`), `<CCG_BTW>` notes, and final summaries/reports—MUST be written in **Simplified Chinese (简体中文)** (keep code identifiers, file paths, and CLI commands unchanged).
""".strip()


def _parse_ccg_decisions_and_btw(text: str) -> tuple[dict | None, list[str]]:
    """Extract optional <CCG_DECISION> payload and all <CCG_BTW> notes from agent output."""
    if not text:
        return None, []
    btw_notes = [m.strip() for m in BTW_BLOCK_RE.findall(text) if m and m.strip()]

    decision_matches = DECISION_BLOCK_RE.findall(text)
    if not decision_matches:
        return None, btw_notes

    raw_block = decision_matches[-1].strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", raw_block)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    parsed = _extract_first_json_object(cleaned)
    if parsed is not None:
        decision_obj = {
            "summary": str(parsed.get("summary") or "Decision required from user"),
            "severity": str(parsed.get("severity") or "blocking"),
            "questions": parsed.get("questions") if isinstance(parsed.get("questions"), list) else [],
            "raw": raw_block,
        }
    else:
        decision_obj = {
            "summary": raw_block.splitlines()[0][:200] if raw_block else "Decision required from user",
            "severity": "blocking",
            "questions": [],
            "raw": raw_block,
        }
    return decision_obj, btw_notes


def _append_decisions_md(ccg_dir: Path, heading: str, body_lines: list[str]) -> Path:
    """Append timestamped decisions or BTW notes to .ccg/decisions.md."""
    dec_md = ccg_dir / "decisions.md"
    if not dec_md.exists():
        dec_md.write_text(
            "# CCG User Decisions & BTW Constraints\n\n"
            "All confirmed user decisions and mid-run BTW constraints are recorded here and shared across Antigravity, Claude CLI, and Codex CLI.\n\n",
            encoding="utf-8",
        )
    ts = dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="microseconds")
    section = [f"## [{ts}] {heading}"] + [line for line in body_lines if line is not None] + ["", ""]
    with dec_md.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(section))
    return dec_md


def _inject_ccg_protocol_and_decisions(
    prompt: str, ccg_dir: Path, is_resume: bool, harness: str, *, english: bool = False,
) -> str:
    """Inject shared .ccg/decisions.md constraints and escalation protocol into fresh CLI prompts."""
    if is_resume:
        return prompt
    parts = [prompt.rstrip()]
    dec_md = ccg_dir / "decisions.md"
    if not english and dec_md.exists():
        content = dec_md.read_text(encoding="utf-8", errors="ignore").strip()
        if content:
            if len(content) > 8000:
                content = "...(earlier entries truncated; read .ccg/decisions.md for full history)...\n" + content[-8000:]
            parts.append(
                "## Confirmed User Decisions & BTW Constraints (MUST FOLLOW)\n" + content
            )
    if "<CCG_DECISION>" not in prompt:
        coordinator = ("Antigravity can ask the user via `ask_question`"
                       if harness == "antigravity" else "the host can ask the user in chat")
        note = CCG_ESCALATION_PROTOCOL_NOTE.replace("{coordinator}", coordinator)
        parts.append(note.replace(" (简体中文)", "") if english else note)
    return "\n\n---\n\n".join(parts) + "\n"


def _append_notes(ccg_dir: Path, heading: str, notes: list[str]) -> Path:
    path = ccg_dir / "notes.md"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(f"## [{now_iso()}] {heading}\n")
        stream.write("\n".join(f"- {note}" for note in notes) + "\n\n")
    return path

def atomic_write_json(path: Path, data: dict) -> None:
    """Atomically write JSON via temp file + os.replace to prevent corruption."""
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _try_load_state(workdir: Path) -> tuple[Path, dict | None]:
    state_path = workdir / ".ccg" / "workflow_state.json"
    if not state_path.exists():
        return state_path, None
    try:
        return state_path, json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state_path, None


def load_state(workdir: Path) -> tuple[Path, dict]:
    state_path = workdir / ".ccg" / "workflow_state.json"
    if not state_path.exists():
        raise FileNotFoundError(
            f"No CCG workflow state found at {state_path}. Run 'init' first."
        )
    return state_path, json.loads(state_path.read_text(encoding="utf-8"))


class RunnerError(Exception):
    def __init__(self, code, reason, **details):
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.details = details


class _NoStateWrite(Exception):
    def __init__(self, result):
        self.result = result


def _update_workflow(workdir, snapshot, mutate, *, allow_missing=False):
    from ccg_state import try_update_state

    expected = (snapshot or {}).get("workflow_id")

    def guarded(current):
        # The shared API treats a missing ID as an unchecked update. Also guard
        # legacy files and operations that started before a workflow existed.
        if expected is None and (current.get("workflow_id") is not None
                                 or bool(current) != (snapshot is not None)):
            raise _NoStateWrite({"saved": False, "stale_workflow": True})
        if snapshot is None and not allow_missing:
            raise _NoStateWrite({"saved": False})
        mutate(current)

    try:
        return try_update_state(workdir, guarded, expect_workflow_id=expected)
    except _NoStateWrite as exc:
        return exc.result


def _state_result(saved):
    return {
        "state_saved": saved["saved"],
        **{key: True for key in ("stale_workflow", "lock_timeout") if saved.get(key)},
    }


def _require_saved(saved):
    if not saved["saved"]:
        reason = "stale_workflow" if saved.get("stale_workflow") else "state_lock_timeout"
        raise RunnerError(1, reason, **_state_result(saved))


def _capabilities(workdir):
    from ccg_roles import ENGINE_EFFORTS

    _, state = _try_load_state(workdir)
    return {
        "codex": {"default_model": detect_default_codex_model(), "efforts": ENGINE_EFFORTS["codex-cli"]},
        "claude": {"efforts": ENGINE_EFFORTS["claude-cli"], "sandbox_modes": ["direct", "mapped"]},
        "external_gemini_policy": _external_gemini_policy(workdir),
        "role_policy": (state or {}).get("role_policy", "optional"),
    }


def _gemini_policy_fields(policy: str) -> dict:
    return {"external_gemini_policy": policy, "external_gemini_allowed": policy != "off"}


def _saved_external_gemini_policy(workdir: Path) -> str | None:
    """Prefer a workflow decision, then a decision recorded before init."""
    path, state = _try_load_state(workdir)
    if not isinstance(state, dict):
        if path.exists():
            return "off"
        state = {}
    if "external_gemini_policy" not in state and "external_gemini_allowed" not in state:
        try:
            state = json.loads((path.parent / "external_gemini_policy.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return "off"
        if not isinstance(state, dict):
            return "off"
    if "external_gemini_policy" in state:
        policy = state["external_gemini_policy"]
        return policy if policy in EXTERNAL_GEMINI_POLICIES else "off"
    return "all" if state.get("external_gemini_allowed") is True else "off"


def _restrict_gemini_policy(recorded: str) -> str:
    value = _env_str("CCG_ALLOW_EXTERNAL_GEMINI").lower()
    if value in ("0", "false", "off", "no"):
        return "off"
    if recorded == "off":
        return "off"
    if value in ("review", "review_only") or recorded == "review_only":
        return "review_only"
    if value in ("1", "true", "on", "yes", "all"):
        return "all"
    return recorded


def _external_gemini_policy(workdir: Path, *, default: str = "all") -> str:
    """Let the environment narrow the recorded policy."""
    return _restrict_gemini_policy(_saved_external_gemini_policy(workdir) or default)

def _external_gemini_allowed(workdir: Path, *, review: bool) -> bool:
    policy = _external_gemini_policy(workdir)
    return policy == "all" or (policy == "review_only" and review)


def _effective_topology(harness: str, workdir: Path) -> dict[str, list[str]]:
    chains = TOPOLOGIES[harness]
    policy = _external_gemini_policy(workdir)
    if harness == "antigravity" or policy == "all":
        return chains
    result = {role: [engine for engine in chain if engine != "gemini-api"] for role, chain in chains.items()}
    if policy == "review_only":
        result["review"] = chains.get("review", chains["backend_and_review"])
    return result


def _detect_harness(flag: str = "auto", workdir: Path | None = None) -> tuple[str, str]:
    """Resolve explicit choices before checking inherited host markers."""
    if flag in HARNESSES:
        return flag, "flag"
    override = _env_str("CCG_HARNESS").lower()
    if override in HARNESSES:
        return override, "env:CCG_HARNESS"
    _, state = _try_load_state(workdir or Path.cwd())
    if isinstance(state, dict) and state.get("harness") in HARNESSES:
        return state["harness"], "state"
    if os.environ.get("CLAUDECODE") == "1":
        return "claude-code", "env:CLAUDECODE"
    for harness, markers in (
        ("claude-code", ("CLAUDE_CODE_ENTRYPOINT",)),
        ("codex", ("CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_CI")),
        ("antigravity", ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID")),
    ):
        for name in markers:
            if name in os.environ:
                return harness, f"env:{name}"
    return "antigravity", "default"


def _harness_info(args: argparse.Namespace, workdir: Path) -> dict:
    harness, reason = _detect_harness(args.harness, workdir)
    info = {"harness": harness, "harness_reason": reason}
    warnings = []
    if (harness, args.command) in (("claude-code", "claude-exec"), ("codex", "codex-exec")):
        warnings.append("recursive_host_invocation")
    if harness != "antigravity":
        for option in ("swarm_models_json", "swarm_models_file"):
            if getattr(args, option, None) is not None:
                warnings.append(f"--{option.replace('_', '-')} ignored for {harness}")
    if warnings:
        info["warnings"] = warnings
    return info


def _parse_semver(version_output: str) -> tuple[int, int, int]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version_output)
    if not match:
        return (0, 0, 0)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _auto_binary(candidate: Path, cwd: Path, workdir: Path | None = None) -> str | None:
    """Reject executables in the launch directory or anywhere in the target project."""
    try:
        candidate = candidate.absolute()
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            return None
        # Check the PATH entry, directory symlinks and the executable's final target.
        parents = (candidate.parent, candidate.parent.resolve(), candidate.resolve().parent)
        if cwd in parents:
            return None
        if workdir is not None:
            project = workdir.resolve()
            if project != Path.home().resolve() and any(p.is_relative_to(project) for p in parents):
                return None
        return str(candidate)
    except (OSError, RuntimeError, ValueError):
        return None


def _path_binary(name: str, env: dict[str, str], workdir: Path | None = None) -> str | None:
    """Search PATH explicitly. Older Windows shutil.which prepends the current directory."""
    cwd = Path.cwd().resolve()
    names = [name]
    if os.name == "nt":
        extensions = (env.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";")
        if not any(ext and name.lower().endswith(ext.lower()) for ext in extensions):
            names = [name + ext for ext in extensions if ext.startswith(".") and not os.path.dirname(ext)]
    for entry in env.get("PATH", "").split(os.pathsep):
        if os.name == "nt":
            entry = entry.strip('"')
        if not entry or entry == ".":
            continue
        for filename in names:
            path = _auto_binary(Path(entry) / filename, cwd, workdir)
            if path:
                return path
    return None


def _binary_override(
    name: str, env: dict[str, str] | None = None, workdir: Path | None = None,
) -> str | None:
    environ = os.environ if env is None else env
    value = environ.get(name, "").strip()
    if not value:
        return None
    if os.path.dirname(value):
        path = os.path.expanduser(value)
    else:
        path = _path_binary(value, environ, workdir)
    if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
        raise FileNotFoundError(f"No executable found for {name}={value}")
    return os.path.abspath(path)


def find_codex_binary(workdir: Path | None = None) -> tuple[str, str]:
    return _find_cli_binary("codex", "CCG_CODEX_BIN", ["/usr/lib/chatgpt/resources/codex"], workdir)


def find_claude_binary(workdir: Path | None = None, *, probe_env: dict | None = None) -> tuple[str, str]:
    return _find_cli_binary("claude", "CCG_CLAUDE_BIN", [], workdir, probe_env=probe_env)


def _run_claude_probe(
    cmd: list[str], timeout: float, env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Retry a slow Claude startup once, without retrying other probe errors."""
    key = "CCG_CLAUDE_PROBE_TIMEOUT_SCALE"
    try:
        scale = float((env or {}).get(key, _env_str(key, "1.0")))
    except ValueError:
        scale = 1.0
    if scale > 0 and math.isfinite(timeout * scale):
        timeout *= scale

    def run() -> subprocess.CompletedProcess:
        return subprocess.run(cmd, env=env, capture_output=True, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=timeout, check=False)

    try:
        return run()
    except subprocess.TimeoutExpired:
        return run()


def _find_cli_binary(
    name: str, variable: str, system_paths: list[str], workdir: Path | None = None,
    *, probe_env: dict | None = None,
) -> tuple[str, str]:
    """Use an explicit override or select the highest-version executable on this system."""
    override = _binary_override(variable, workdir=workdir)
    cwd = Path.cwd().resolve()
    raw_candidates = [override] if override else [
        *(_auto_binary(Path(path), cwd, workdir) for path in system_paths),
        _auto_binary(Path.home() / ".local" / "bin" / name, cwd, workdir),
        _path_binary(name, os.environ, workdir),
    ]
    seen_real: set[str] = set()
    best: tuple[tuple[int, int, int], str, str] | None = None

    for cand in raw_candidates:
        if not cand:
            continue
        p = Path(cand).expanduser()
        if not (p.is_file() and os.access(p, os.X_OK)):
            continue
        real = str(p.resolve())
        if real in seen_real:
            continue
        seen_real.add(real)
        try:
            cmd = [str(p), "--version"]
            if name == "claude":
                proc = _run_claude_probe(cmd, CLAUDE_VERSION_PROBE_TIMEOUT, env=probe_env)
            else:
                proc = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        ver_str = (proc.stdout or proc.stderr).strip()
        ver_tuple = _parse_semver(ver_str)
        if best is None or ver_tuple > best[0]:
            best = (ver_tuple, str(p), ver_str or "unknown")

    if best is None:
        raise RuntimeError(
            f"No executable '{name}' binary found. Install {name.title()} CLI or set {variable}."
        )
    return best[1], best[2]


def _extract_first_json_object(text: str) -> dict | None:
    """Extract the first JSON object from stdout (tolerating trailing ANSI/control noise)."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = stripped.find("{")
    if start == -1:
        return None
    decoder = json.JSONDecoder()
    try:
        obj, _ = decoder.raw_decode(stripped[start:])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def check_claude_auth(claude_bin: str, env: dict[str, str]) -> dict:
    """Check Claude Code CLI authentication status via `claude auth status`."""
    try:
        proc = _run_claude_probe([claude_bin, "auth", "status"], CLAUDE_AUTH_PROBE_TIMEOUT, env)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"logged_in": False, "detail": str(exc), "auth_method": None, "subscription_type": None}

    raw = _mask_emails((proc.stdout or proc.stderr or "").strip())
    parsed = _extract_first_json_object(raw)
    if parsed is not None:
        logged_in = bool(parsed.get("loggedIn"))
        auth_method = parsed.get("authMethod")
        sub_type = parsed.get("subscriptionType")
        detail = f"{auth_method or 'unknown'}/{sub_type or 'unknown'}" if logged_in else raw[:200]
        return {
            "logged_in": logged_in,
            "detail": detail,
            "auth_method": auth_method,
            "subscription_type": sub_type,
            "expires_at": parsed.get("loginExpiresAt"),
        }
    return {
        "logged_in": proc.returncode == 0 and "loggedIn" in raw and "true" in raw.lower(),
        "detail": raw[:200] or f"exit_code={proc.returncode}",
        "auth_method": None,
        "subscription_type": None,
    }


def _codex_auth_source() -> str | None:
    """Check local login evidence independently of account plan restrictions."""
    if _env_str("OPENAI_API_KEY") or _env_str("CODEX_API_KEY"):
        return "env"
    auth_path = CODEX_HOME / "auth.json"
    try:
        if not auth_path.is_file():
            return None
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return "auth.json" if isinstance(auth, dict) and auth else None


def _codex_login_status(codex_bin: str, env: dict[str, str]) -> tuple[bool, str]:
    proc = subprocess.run(
        [codex_bin, "login", "status"],
        stdin=subprocess.DEVNULL,
        env=env,
        capture_output=True,
        encoding="utf-8", errors="replace",
        timeout=10,
        check=False,
    )
    return proc.returncode == 0, _mask_emails((proc.stdout or proc.stderr).strip())


def _decode_jwt_payload(token: str | None) -> dict:
    """Decode JWT payload claims without verifying signature (local metadata inspection only)."""
    if not token or "." not in token:
        return {}
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return {}
        seg = parts[1]
        seg += "=" * (-len(seg) % 4)
        decoded = base64.urlsafe_b64decode(seg.encode("ascii"))
        obj = json.loads(decoded.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _load_codex_allowed_emails() -> set[str]:
    allowed: set[str] = set()
    env_raw = _env_str("CCG_CODEX_ALLOWED_EMAILS")
    for item in env_raw.split(","):
        cleaned = item.strip().lower()
        if cleaned:
            allowed.add(cleaned)
    try:
        data = json.loads(CODEX_PERSONAL_POLICY_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if _env_str("CCG_CODEX_POLICY_FILE") or CODEX_PERSONAL_POLICY_FILE.is_symlink():
            raise
        return allowed
    emails = data.get("allowed_emails") if isinstance(data, dict) else None
    if not isinstance(emails, list) or any(not isinstance(item, str) or not item.strip() for item in emails):
        raise ValueError("expected an allowed_emails array of nonempty strings")
    allowed.update(item.strip().lower() for item in emails)
    return allowed


def _mask_email(email: str | None) -> str | None:
    if not email or SHOW_EMAIL:
        return email
    local, sep, domain = email.strip().rpartition("@")
    return f"{local[:1]}***@{domain}" if sep and local else "***"


def _mask_emails(text: str) -> str:
    """Also handle login messages and routing reasons from older checkpoints."""
    if SHOW_EMAIL or "@" not in text:
        return text
    return re.sub(r"(?<![\w.+%-])[\w.+%-]+@(?:[\w-]+\.)+[A-Za-z]{2,}\b",
                  lambda m: _mask_email(m.group()), text)


def _mask_state_accounts(state: dict) -> None:
    """Redact older account and isolation metadata for display, leaving user text intact."""
    if SHOW_EMAIL:
        return
    routing = state.get("active_routing") or {}
    for record in (state, routing):
        if record.get("cn_policy_triggers"):
            record["cn_policy_triggers"] = [_mask_emails(t) for t in record["cn_policy_triggers"]]
    for record in (routing.get("architect_lead"), routing.get("backend_and_review"),
                   state.get("claude_quota"), state.get("codex_quota"), *state.get("model_switches", [])):
        if record and record.get("reason"):
            record["reason"] = _mask_emails(record["reason"])


def check_codex_personal_account() -> dict:
    """Report local plan metadata and optionally enforce the personal account policy."""
    auth_path = CODEX_HOME / "auth.json"
    disabled = CODEX_ACCOUNT_GUARD == "off"
    info = {
        "ok": disabled,
        "guard": CODEX_ACCOUNT_GUARD,
        "reason": "guard_disabled" if disabled else "codex_auth_missing (~/.codex/auth.json not found)",
        "email": None,
        "auth_mode": None,
        "access_plan_type": None,
        "id_plan_type": None,
        "access_account_id": None,
        "id_account_id": None,
        "cloud_config_cache_present": (CODEX_HOME / "cloud-config-bundle-cache.json").exists(),
    }
    if not disabled:
        try:
            allowed_emails = _load_codex_allowed_emails()
        except (OSError, ValueError) as exc:
            info["reason"] = f"codex_policy_file_error ({CODEX_PERSONAL_POLICY_FILE}: {exc})"
            return info
    if not auth_path.exists():
        return info

    try:
        auth_data = json.loads(auth_path.read_text(encoding="utf-8"))
        auth_mode = auth_data.get("auth_mode")
        tokens = auth_data.get("tokens") or {}
        access_claims = _decode_jwt_payload(tokens.get("access_token"))
        id_claims = _decode_jwt_payload(tokens.get("id_token"))
        access_auth = access_claims.get("https://api.openai.com/auth") or {}
        id_auth = id_claims.get("https://api.openai.com/auth") or {}
        access_profile = access_claims.get("https://api.openai.com/profile") or {}

        email = access_profile.get("email") or id_claims.get("email")
        access_plan = str(access_auth.get("chatgpt_plan_type") or "").strip().lower() or None
        id_plan = str(id_auth.get("chatgpt_plan_type") or "").strip().lower() or None
        access_account_id = access_auth.get("chatgpt_account_id") or tokens.get("account_id")
        id_account_id = id_auth.get("chatgpt_account_id")
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        if not disabled:
            info["reason"] = f"codex_auth_unreadable ({exc})"
        return info

    info.update({
        "ok": True,
        "email": _mask_email(str(email)) if email else None,
        "auth_mode": auth_mode,
        "access_plan_type": access_plan,
        "id_plan_type": id_plan,
        "access_account_id": access_account_id,
        "id_account_id": id_account_id,
    })
    if disabled:
        return info

    info["reason"] = "personal_account_verified"
    if auth_mode == "chatgpt":
        if access_plan in CODEX_DISALLOWED_PLAN_TYPES:
            info["ok"] = False
            info["reason"] = (
                f"codex_company_workspace_blocked (access_plan={access_plan}); "
                "must use personal account (plus/pro/free), not company/business workspace"
            )
            return info
        if id_plan in CODEX_DISALLOWED_PLAN_TYPES:
            info["ok"] = False
            info["reason"] = (
                f"codex_company_workspace_residue_blocked (id_plan={id_plan}, access_plan={access_plan}); "
                "run `codex logout && codex login` and select Personal workspace"
            )
            return info
        if access_account_id and id_account_id and access_account_id != id_account_id:
            info["ok"] = False
            info["reason"] = (
                f"codex_workspace_mismatch ({str(access_account_id)[:8]} != {str(id_account_id)[:8]}); "
                "run `codex logout && codex login` with Personal workspace"
            )
            return info

    if allowed_emails:
        if not email or str(email).strip().lower() not in allowed_emails:
            info["ok"] = False
            info["reason"] = (
                f"codex_email_not_allowed ({info['email'] or 'unknown'}); "
                "must match personal allowlist in CCG_CODEX_ALLOWED_EMAILS or ~/.codex/ccg_personal_policy.json"
            )
            return info

    return info


def _extract_profile_proxy() -> str | None:
    profile = Path.home() / ".profile"
    if not profile.is_file():
        return None
    try:
        text = profile.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    pattern = r'^\s*export\s+(?:HTTPS_PROXY|HTTP_PROXY|ALL_PROXY)\s*=\s*["\']?([^"\'\s#]+)'
    matches = re.findall(pattern, text, flags=re.MULTILINE | re.IGNORECASE)
    for val in matches:
        if val.startswith(("http://", "https://", "socks")):
            return val
    return None


def _proxy_setting() -> str | None:
    if "CCG_PROXY" not in os.environ:
        return _extract_profile_proxy()
    value = _env_str("CCG_PROXY")
    return None if value.lower() in ("", "off", "none") else value


def _proxy_display(value: str | None) -> str | None:
    """Keep credentials and query strings out of reports."""
    if not value:
        return None
    try:
        parts = urllib.parse.urlsplit(value if "://" in value else "//" + value)
        host = parts.netloc.rsplit("@", 1)[-1]
        return (f"{parts.scheme}://" if parts.scheme else "") + host
    except ValueError:
        return "***"


def build_codex_env() -> tuple[dict[str, str], str | None]:
    """Apply the explicit or profile proxy without probing the network."""
    env = os.environ.copy()
    local_bin = str(Path.home() / ".local" / "bin")
    current_path = env.get("PATH", "")
    if local_bin not in current_path.split(os.pathsep):
        env["PATH"] = f"{local_bin}{os.pathsep}{current_path}" if current_path else local_bin

    candidate = _proxy_setting()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        if candidate:
            env[key] = candidate
        else:
            env.pop(key, None)
    if candidate:
        env["NO_PROXY"] = "localhost,127.0.0.1,::1"
        env["no_proxy"] = "localhost,127.0.0.1,::1"
    return env, _proxy_display(candidate)


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def _load_gemini_api_env(base_env: dict[str, str]) -> dict[str, str]:
    """Return env copy with GEMINI_API_KEY loaded from ~/.config/gemini-api/env if unset."""
    env = dict(base_env)
    if env.get("GEMINI_API_KEY"):
        return env
    if GEMINI_API_ENV_FILE.is_file():
        for raw_line in GEMINI_API_ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k == "GEMINI_API_KEY" and v:
                env["GEMINI_API_KEY"] = v
                break
    return env


def _gemini_api_path(env: dict[str, str], workdir: Path | None = None) -> str:
    """Check for the executable without starting Gemini during routing."""
    override = _binary_override("CCG_GEMINI_API_BIN", env, workdir)
    path = (override or _path_binary("gemini-api", env, workdir)
            or _auto_binary(Path.home() / ".local" / "bin" / "gemini-api", Path.cwd().resolve(), workdir))
    if path:
        return path
    raise FileNotFoundError("gemini-api CLI not found in PATH or ~/.local/bin/gemini-api")


def find_gemini_api_binary(env: dict[str, str], workdir: Path | None = None) -> tuple[str, str]:
    """Locate the official gemini-api CLI binary and return (path, version)."""
    path = _gemini_api_path(env, workdir)
    proc = subprocess.run(
        [path, "--version"],
        stdin=subprocess.DEVNULL,
        env=env,
        capture_output=True,
        encoding="utf-8", errors="replace",
        timeout=10,
        check=False,
    )
    ver_line = (proc.stdout or proc.stderr).strip().splitlines()
    return path, ver_line[0].strip() if ver_line else "unknown"


def _extract_gemini_api_text(payload: dict) -> str:
    """Extract concatenated model_output text from gemini-api JSON response."""
    chunks: list[str] = []
    for step in payload.get("steps", []) or []:
        if step.get("type") != "model_output":
            continue
        for item in step.get("content", []) or []:
            if item.get("type") == "text" and item.get("text"):
                chunks.append(str(item["text"]))
    return "".join(chunks).strip()


def _codex_model_default() -> tuple[str, str]:
    cfg = CODEX_HOME / "config.toml"
    try:
        text = cfg.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = ""
    for line in text.splitlines():
        if line.lstrip().startswith("["):
            break
        match = re.match(r"""^\s*model\s*=\s*(["'])(.+?)\1""", line)
        if match:
            return match.group(2), "config_toml"
    configured = _env_str("CCG_CODEX_DEFAULT_MODEL")
    return (configured, "env") if configured else ("gpt-6.2-sol", "builtin")


def detect_default_codex_model() -> str:
    return _codex_model_default()[0]


def list_cached_codex_models() -> list[str]:
    cache_path = CODEX_HOME / "models_cache.json"
    if not cache_path.exists():
        return []
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    models = data.get("models", []) if isinstance(data, dict) else []
    return [
        m.get("slug")
        for m in models
        if isinstance(m, dict) and m.get("visibility") == "list" and m.get("slug")
    ]


def _json_events(stdout: str):
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _event_error(event):
    error = event.get("error") or event.get("message") or event
    return json.dumps(error, ensure_ascii=False) if isinstance(error, dict) else str(error)


def _parse_codex_jsonl(stdout_text: str) -> dict:
    thread_id = usage = model = None
    messages, errors = [], []
    completed = failed = False
    for event in _json_events(stdout_text):
        kind = event.get("type")
        if kind in ("thread.started", "turn.started", "turn.completed"):
            model = event.get("model") or model
        if kind == "thread.started":
            thread_id = event.get("thread_id") or thread_id
        elif kind == "turn.started":
            completed = False
            messages.clear()
        elif kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                messages.append(item["text"])
        elif kind == "turn.completed":
            completed = True
            usage = event.get("usage")
        elif kind in ("turn.failed", "error"):
            failed = failed or kind == "turn.failed"
            errors.append(_event_error(event))
    return {
        "thread_id": thread_id, "usage": usage, "agent_message": "\n\n".join(messages).strip(),
        "reported_model": model if isinstance(model, str) else None,
        "completed": completed, "failed": failed, "errors": errors,
    }


def _quota_diagnostic(text: str) -> str | None:
    for line in text.splitlines():
        if any(re.search(pattern, line, re.IGNORECASE) for pattern in QUOTA_ERROR_PATTERNS):
            return line.strip()[:200]
    return None


def _active_cooldown(quota: dict, engine: str) -> bool:
    if not isinstance(quota, dict) or not quota.get("exhausted"):
        return False
    try:
        exhausted = dt.datetime.fromisoformat(quota["exhausted_at"])
    except (KeyError, ValueError, TypeError):
        return False
    if exhausted.tzinfo is None:
        exhausted = exhausted.replace(tzinfo=dt.timezone.utc)
    seconds = CLAUDE_COOLDOWN_SECONDS if engine == "claude" else CODEX_COOLDOWN_SECONDS
    return (dt.datetime.now(dt.timezone.utc) - exhausted).total_seconds() < seconds


def _cooldown(state, engine, retry=False):
    quota = (state or {}).get(f"{engine}_quota") or {}
    return quota if not retry and _active_cooldown(quota, engine) else None


def _apply_quota_result(state, engine, outcome, fallback_model, observed, diagnostic=None):
    field = f"{engine}_quota"
    current = state.get(field) or {}
    if outcome == "quota_exhausted":
        if _active_cooldown(current, engine):
            state[field] = {**current, "fallback_model": fallback_model}
        else:
            state[field] = {"exhausted": True, "exhausted_at": now_iso(), "reason": outcome,
                            "diagnostic": diagnostic, "fallback_model": fallback_model}
    elif outcome == "ok" and current == observed and current.get("exhausted"):
        state[field] = {**current, "exhausted": False, "cleared_at": now_iso(), "reason": "recovered"}


def _parse_claude_json(stdout_text: str) -> dict:
    result = {}
    session = model = None
    errors = []
    for event in _json_events(stdout_text):
        session = event.get("session_id") or session
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            model = event.get("model") or model
        elif kind == "result":
            result = event
        elif kind in ("turn.failed", "error"):
            errors.append(_event_error(event))
    model_usage = result.get("modelUsage")
    model = result.get("model") or model
    if not model and isinstance(model_usage, dict) and len(model_usage) == 1:
        model = next(iter(model_usage))
    is_error = bool(result.get("is_error") or str(result.get("subtype", "")).startswith("error"))
    text = result.get("result")
    text = text.strip() if isinstance(text, str) else ""
    if is_error:
        errors.extend([text, *map(str, result.get("errors") or [])])
        if result.get("api_error_status") in (429, 529, "429", "529"):
            errors.append(f"HTTP status: {result['api_error_status']}")
    return {
        "session_id": result.get("session_id") or session, "result": text, "completed": bool(result),
        "reported_model": model if isinstance(model, str) else None, "errors": errors,
        "is_error": is_error, "api_error_status": result.get("api_error_status"), "subtype": result.get("subtype"),
        "usage": result.get("usage"), "model_usage": model_usage, "total_cost_usd": result.get("total_cost_usd"),
        "permission_denials": result.get("permission_denials") or [],
    }

def _apply_claude_streaming_env(env: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Apply Claude CLI streaming watchdog & no-nonstreaming-fallback defaults to child env only.

    Explicit caller-provided values (including "0") are preserved.
    """
    out = dict(env)
    defaults = {
        "CLAUDE_STREAM_IDLE_TIMEOUT_MS": str(DEFAULT_CLAUDE_STREAM_IDLE_TIMEOUT_MS),
        "CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS": str(DEFAULT_CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS),
        "CLAUDE_STREAM_FIRST_BYTE_TIMEOUT_MS": str(DEFAULT_CLAUDE_STREAM_FIRST_BYTE_TIMEOUT_MS),
        "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
        "API_TIMEOUT_MS": str(DEFAULT_CLAUDE_API_TIMEOUT_MS),
    }
    effective: dict[str, str] = {}
    for key, val in defaults.items():
        if key not in out or not str(out[key]).strip():
            out[key] = val
        effective[key] = str(out[key])
    return out, effective


def _inspect_proc_health(pid: int) -> str:
    """Best-effort read-only /proc health snapshot for a running child process."""
    if pid <= 0:
        return "proc=invalid"
    parts: list[str] = []
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_text.rfind(")")
        if rparen != -1:
            fields = stat_text[rparen + 2 :].split()
            if len(fields) >= 13:
                state_ch = fields[0]
                utime = int(fields[11])
                stime = int(fields[12])
                clk = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
                cpu_sec = (utime + stime) / max(1, clk)
                parts.append(f"state={state_ch}")
                parts.append(f"cpu={cpu_sec:.1f}s")
    except (OSError, ValueError):
        parts.append("state=exited_or_unreadable")
    try:
        fd_dir = Path(f"/proc/{pid}/fd")
        total_fds = 0
        sock_fds = 0
        for entry in fd_dir.iterdir():
            total_fds += 1
            try:
                if os.readlink(entry).startswith("socket:"):
                    sock_fds += 1
            except OSError:
                pass
        parts.append(f"fds={total_fds}")
        parts.append(f"sockets={sock_fds}")
    except OSError:
        pass
    return " ".join(parts) if parts else "proc=unknown"


def _terminate_proc(
    proc: subprocess.Popen[str],
    *,
    use_pgid: bool = False,
    grace_sec: float = 2.0,
    done_event: threading.Event | None = None,
) -> None:
    """Gracefully terminate a child process (and its process group if isolated), then SIGKILL."""
    def _needs_pgid_cleanup() -> bool:
        return bool(use_pgid and os.name == "posix" and proc.pid > 0 and done_event is not None and not done_event.is_set())

    if proc.poll() is not None and not _needs_pgid_cleanup():
        return
    try:
        if use_pgid and os.name == "posix" and proc.pid > 0:
            os.killpg(proc.pid, signal.SIGTERM)
        elif proc.poll() is None:
            proc.terminate()
    except OSError:
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass

    deadline = time.monotonic() + max(0.0, grace_sec)
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _needs_pgid_cleanup():
            break
        time.sleep(0.05)

    if proc.poll() is None or _needs_pgid_cleanup():
        try:
            if use_pgid and os.name == "posix" and proc.pid > 0:
                os.killpg(proc.pid, signal.SIGKILL)
            elif proc.poll() is None:
                proc.kill()
        except OSError:
            try:
                if proc.poll() is None:
                    proc.kill()
            except OSError:
                pass


def _format_claude_tool_progress(name: str, tool_input: object) -> str:
    if not isinstance(tool_input, dict):
        return name
    for key in ("file_path", "path", "command", "pattern", "description", "url", "query"):
        val = tool_input.get(key)
        if val:
            s = str(val).replace("\n", " ").strip()
            if len(s) > 100:
                s = s[:97] + "..."
            return f"{name}({s})"
    return name


def _run_claude_streaming(
    cmd: list[str],
    workdir: Path,
    env: dict[str, str],
    prompt_text: str,
    timeout_sec: int | None,
    stall_timeout_sec: int | None = DEFAULT_CLAUDE_STALL_TIMEOUT_SECONDS,
    heartbeat_sec: float = DEFAULT_CLAUDE_HEARTBEAT_SECONDS,
    soft_warn_stages: tuple[float, ...] = DEFAULT_CLAUDE_SOFT_WARN_STAGES,
    poll_interval_sec: float = 0.5,
) -> tuple[int, str, str, dict, bool]:
    """Run Claude Code CLI with stream-json, partial-event tracking, and tiered stall guardrails.

    Soft warnings fire at 120s / 180s / 300s (by default) without killing healthy deep thinking.
    Hard stall abort fires only in `model_wait` phase after `stall_timeout_sec` (default 420s)
    of zero non-ping model progress. Local heartbeats never reset the model-progress timer.
    """
    start_ts = time.monotonic()
    log_lock = threading.Lock()

    def _log(msg: str) -> None:
        elapsed = max(0, int(time.monotonic() - start_ts))
        mm, ss = divmod(elapsed, 60)
        with log_lock:
            try:
                sys.stderr.write(f"[claude-exec +{mm:02d}:{ss:02d}] {msg}\n")
                sys.stderr.flush()
            except OSError:
                pass

    use_pgid = os.name == "posix"
    popen_kwargs: dict[str, object] = {
        "cwd": str(workdir),
        "env": env,
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if use_pgid:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]

    state_lock = threading.Lock()
    stdout_done = threading.Event()

    stdout_lines: list[str] = []
    stderr_chunks: list[str] = []
    stderr_bytes = 0
    stderr_cap_bytes = 262144
    stderr_truncated = False

    init_session_id: str | None = None
    init_tools: list[str] | None = None
    last_text_snippet = ""

    first_stdout_ts: float | None = None
    first_stream_event_ts: float | None = None
    last_stdout_ts: float | None = None
    last_stderr_ts: float | None = None
    last_model_progress_ts: float = start_ts
    last_stream_ping_ts: float | None = None
    last_progress_log_ts: float = start_ts
    result_ts: float | None = None

    phase = "model_wait"  # "model_wait" | "tool_exec" | "done"
    in_api_stream = False
    pending_tools: dict[str, str] = {}
    stream_event_count = 0
    ping_count = 0
    thinking_deltas = 0
    text_deltas = 0
    tool_deltas = 0
    last_event_desc = "startup"
    warned_stages: set[float] = set()

    timed_out = False
    stalled = False
    stall_reason: str | None = None
    stall_abort_idle_sec: float | None = None

    def _write_stdin() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(prompt_text)
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def _read_stderr() -> None:
        nonlocal last_stderr_ts, stderr_bytes, stderr_truncated
        assert proc.stderr is not None
        try:
            for line in proc.stderr:
                now = time.monotonic()
                with state_lock:
                    last_stderr_ts = now
                    line_len = len(line.encode("utf-8", errors="replace"))
                    if stderr_bytes + line_len <= stderr_cap_bytes:
                        stderr_chunks.append(line)
                        stderr_bytes += line_len
                    elif not stderr_truncated:
                        stderr_chunks.append("\n... [stderr truncated at 256KB] ...\n")
                        stderr_truncated = True
        except (OSError, ValueError):
            pass

    def _read_stdout() -> None:
        nonlocal init_session_id, init_tools, last_text_snippet
        nonlocal first_stdout_ts, first_stream_event_ts, last_stdout_ts
        nonlocal last_model_progress_ts, last_stream_ping_ts, last_progress_log_ts, result_ts
        nonlocal phase, in_api_stream, stream_event_count, ping_count
        nonlocal thinking_deltas, text_deltas, tool_deltas, last_event_desc
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                now = time.monotonic()
                line = raw_line.strip()
                ev: dict | None = None
                if line and line.startswith("{"):
                    try:
                        parsed_obj = json.loads(line)
                        if isinstance(parsed_obj, dict):
                            ev = parsed_obj
                    except json.JSONDecodeError:
                        ev = None

                log_messages: list[str] = []
                with state_lock:
                    if first_stdout_ts is None:
                        first_stdout_ts = now
                    last_stdout_ts = now

                    if ev is None:
                        stdout_lines.append(raw_line)
                    else:
                        ev_type = ev.get("type")
                        if ev_type == "stream_event":
                            # Do not retain thousands of partial delta frames in stdout_lines.
                            stream_event_count += 1
                            if first_stream_event_ts is None:
                                first_stream_event_ts = now
                            inner = ev.get("event") if isinstance(ev.get("event"), dict) else {}
                            inner_type = str(inner.get("type") or "")
                            if inner_type == "ping":
                                # Synthetic or keep-alive ping does NOT reset model-progress stall timer.
                                ping_count += 1
                                last_stream_ping_ts = now
                            else:
                                last_model_progress_ts = now
                                warned_stages.clear()
                                if inner_type == "message_start":
                                    in_api_stream = True
                                    if pending_tools:
                                        pending_tools.clear()
                                    phase = "model_wait"
                                    last_event_desc = "stream:message_start"
                                elif inner_type == "message_stop":
                                    in_api_stream = False
                                    phase = "tool_exec" if pending_tools else "model_wait"
                                    last_event_desc = "stream:message_stop"
                                elif inner_type == "content_block_start":
                                    in_api_stream = True
                                    phase = "model_wait"
                                    cb = inner.get("content_block")
                                    cb_type = str(cb.get("type") or "block") if isinstance(cb, dict) else "block"
                                    last_event_desc = f"block_start:{cb_type}"
                                    if cb_type in ("thinking", "redacted_thinking") and (now - last_progress_log_ts) >= 5.0:
                                        last_progress_log_ts = now
                                        log_messages.append(f"stream {cb_type} started")
                                elif inner_type == "content_block_delta":
                                    in_api_stream = True
                                    phase = "model_wait"
                                    delta = inner.get("delta")
                                    dt_type = str(delta.get("type") or "delta") if isinstance(delta, dict) else "delta"
                                    if dt_type in ("thinking_delta", "signature_delta"):
                                        thinking_deltas += 1
                                    elif dt_type == "text_delta":
                                        text_deltas += 1
                                    elif dt_type == "input_json_delta":
                                        tool_deltas += 1
                                    last_event_desc = f"delta:{dt_type}"
                                else:
                                    last_event_desc = f"stream:{inner_type or 'event'}"

                                if heartbeat_sec > 0 and (now - last_progress_log_ts) >= heartbeat_sec:
                                    last_progress_log_ts = now
                                    log_messages.append(
                                        f"stream active ({last_event_desc}, events={stream_event_count}, "
                                        f"thinking={thinking_deltas}, text={text_deltas}, tool={tool_deltas})"
                                    )
                        else:
                            stdout_lines.append(raw_line)
                            if ev_type == "system" and ev.get("subtype") == "init":
                                init_session_id = ev.get("session_id") or init_session_id
                                model = ev.get("model") or "default"
                                raw_tools = ev.get("tools")
                                if isinstance(raw_tools, list):
                                    init_tools = [str(tool) for tool in raw_tools]
                                last_model_progress_ts = now
                                warned_stages.clear()
                                last_event_desc = "init"
                                last_progress_log_ts = now
                                tools_label = ",".join(init_tools) if init_tools is not None else "unknown"
                                log_messages.append(
                                    f"init session={init_session_id or 'unknown'} model={model} tools=[{tools_label}]"
                                )
                            elif ev_type == "assistant":
                                last_model_progress_ts = now
                                warned_stages.clear()
                                msg = ev.get("message") or {}
                                content = msg.get("content") if isinstance(msg, dict) else None
                                saw_tool_use = False
                                if isinstance(content, list):
                                    for item in content:
                                        if not isinstance(item, dict):
                                            continue
                                        it = item.get("type")
                                        if it == "tool_use":
                                            saw_tool_use = True
                                            label = _format_claude_tool_progress(
                                                str(item.get("name") or "tool"), item.get("input")
                                            )
                                            tid = str(item.get("id") or f"tool_{len(pending_tools)}")
                                            pending_tools[tid] = label
                                            last_event_desc = f"tool_use:{item.get('name') or 'tool'}"
                                            last_progress_log_ts = now
                                            log_messages.append(f"tool {label}")
                                        elif it == "text":
                                            txt = str(item.get("text") or "").strip().splitlines()
                                            if txt:
                                                snippet = txt[0][:120]
                                                if snippet and snippet != last_text_snippet:
                                                    last_text_snippet = snippet
                                                    last_event_desc = "assistant:text"
                                                    last_progress_log_ts = now
                                                    log_messages.append(f"text: {snippet}")
                                        elif it in ("thinking", "redacted_thinking"):
                                            last_event_desc = f"assistant:{it}"
                                if saw_tool_use and not in_api_stream:
                                    phase = "tool_exec"
                            elif ev_type == "user":
                                msg = ev.get("message") or {}
                                content = msg.get("content") if isinstance(msg, dict) else None
                                if isinstance(content, list):
                                    saw_tool_result = False
                                    for item in content:
                                        if isinstance(item, dict) and item.get("type") == "tool_result":
                                            saw_tool_result = True
                                            tuid = item.get("tool_use_id")
                                            if tuid is not None:
                                                pending_tools.pop(str(tuid), None)
                                            elif pending_tools:
                                                pending_tools.pop(next(iter(pending_tools)), None)
                                    if saw_tool_result:
                                        last_model_progress_ts = now
                                        warned_stages.clear()
                                        last_event_desc = "tool_result"
                                        if not pending_tools and phase == "tool_exec":
                                            phase = "model_wait"
                            elif ev_type == "result":
                                result_ts = now
                                init_session_id = ev.get("session_id") or init_session_id
                                in_api_stream = False
                                phase = "done"
                                pending_tools.clear()
                                last_model_progress_ts = now
                                warned_stages.clear()
                                last_event_desc = "result"
                                last_progress_log_ts = now
                                turns = ev.get("num_turns")
                                cost = ev.get("total_cost_usd")
                                cost_str = f"${cost:.4f}" if isinstance(cost, (int, float)) else "n/a"
                                log_messages.append(
                                    f"done turns={turns} cost={cost_str} is_error={bool(ev.get('is_error'))}"
                                )

                for msg in log_messages:
                    _log(msg)
        except (OSError, ValueError):
            pass
        finally:
            stdout_done.set()

    writer_t = threading.Thread(target=_write_stdin, daemon=True)
    stderr_t = threading.Thread(target=_read_stderr, daemon=True)
    stdout_t = threading.Thread(target=_read_stdout, daemon=True)
    writer_t.start()
    stderr_t.start()
    stdout_t.start()

    effective_stall = stall_timeout_sec if (stall_timeout_sec is not None and stall_timeout_sec > 0) else None
    active_soft_stages = tuple(
        sorted(s for s in soft_warn_stages if s > 0 and (effective_stall is None or s < effective_stall))
    )
    step_wait = max(0.05, float(poll_interval_sec))

    try:
        while not stdout_done.wait(timeout=step_wait):
            now = time.monotonic()
            action_logs: list[str] = []
            should_terminate = False
            terminate_reason: str | None = None

            with state_lock:
                elapsed = now - start_ts
                idle = now - last_model_progress_ts
                cur_phase = phase
                cur_pending = list(pending_tools.values())
                ev_cnt = stream_event_count
                p_cnt = ping_count
                th_cnt = thinking_deltas
                tx_cnt = text_deltas
                tl_cnt = tool_deltas
                last_ev = last_event_desc

                if timeout_sec is not None and elapsed >= timeout_sec:
                    timed_out = True
                    stall_reason = f"wall_timeout_{timeout_sec}s"
                    should_terminate = True
                    terminate_reason = "wall"
                elif cur_phase == "model_wait" and effective_stall is not None and idle >= effective_stall:
                    stalled = True
                    timed_out = True
                    stall_abort_idle_sec = idle
                    stall_reason = f"stream_stall_{int(idle)}s"
                    should_terminate = True
                    terminate_reason = "stall"
                else:
                    if cur_phase == "model_wait":
                        for stage in active_soft_stages:
                            if idle >= stage and stage not in warned_stages:
                                warned_stages.add(stage)
                                last_progress_log_ts = now
                                stage_label = (
                                    f"{int(stage)}s" if float(stage).is_integer() else f"{stage:.1f}s"
                                )
                                limit_desc = f"{effective_stall}s" if effective_stall else "disabled"
                                if stage >= 300 or stage == active_soft_stages[-1]:
                                    health = _inspect_proc_health(proc.pid)
                                    action_logs.append(
                                        f"[diag] no model progress for {stage_label} "
                                        f"(last={last_ev}, events={ev_cnt}, pings={p_cnt}, {health}; "
                                        f"hard stall limit={limit_desc})"
                                    )
                                elif stage >= 180:
                                    action_logs.append(
                                        f"[warn] no model progress for {stage_label} "
                                        f"(deep thinking wait — not killing at {stage_label}; "
                                        f"last={last_ev}, events={ev_cnt}, pings={p_cnt}, hard limit={limit_desc})"
                                    )
                                else:
                                    action_logs.append(
                                        f"[warn] no model progress for {stage_label} "
                                        f"(waiting on model thinking or network; "
                                        f"last={last_ev}, events={ev_cnt}, pings={p_cnt})"
                                    )

                    if heartbeat_sec > 0 and (now - last_progress_log_ts) >= heartbeat_sec:
                        last_progress_log_ts = now
                        if cur_phase == "tool_exec":
                            tools_preview = ", ".join(cur_pending[:2])
                            if len(cur_pending) > 2:
                                tools_preview += f" (+{len(cur_pending) - 2})"
                            action_logs.append(
                                f"heartbeat phase=tool_exec wait={int(idle)}s tools=[{tools_preview}]"
                            )
                        else:
                            action_logs.append(
                                f"heartbeat phase={cur_phase} idle={int(idle)}s last={last_ev} "
                                f"events={ev_cnt} (thinking={th_cnt}, text={tx_cnt}, tool={tl_cnt}, pings={p_cnt})"
                            )

            for msg in action_logs:
                _log(msg)

            if should_terminate:
                health = _inspect_proc_health(proc.pid)
                if terminate_reason == "stall":
                    _log(
                        f"[abort] stream stalled with no model progress for {int(idle)}s "
                        f"(limit={effective_stall}s, last={last_ev}, events={ev_cnt}, pings={p_cnt}, {health}); "
                        "terminating claude process"
                    )
                else:
                    _log(f"timeout reached ({timeout_sec}s, {health}), terminating claude process")
                _terminate_proc(proc, use_pgid=use_pgid, done_event=stdout_done)
                break

            if proc.poll() is not None:
                # Child exited; allow brief drain of buffered stdout, then break if grandchild leaked FD.
                if not stdout_done.wait(timeout=1.0):
                    _log("claude process exited while stdout stayed open (cleaning up process group)")
                    _terminate_proc(proc, use_pgid=use_pgid, grace_sec=0.5, done_event=stdout_done)
                break
    except BaseException:
        _terminate_proc(proc, use_pgid=use_pgid, grace_sec=1.0, done_event=stdout_done)
        raise
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_proc(proc, use_pgid=use_pgid, grace_sec=0.5, done_event=stdout_done)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if not stdout_done.is_set() and proc.stdout is not None:
            try:
                proc.stdout.close()
            except (OSError, ValueError):
                pass
        writer_t.join(timeout=2)
        stdout_t.join(timeout=2)
        stderr_t.join(timeout=2)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except (OSError, ValueError):
                    pass

    end_ts = time.monotonic()
    with state_lock:
        raw_stdout = "".join(stdout_lines)
        raw_stderr = "".join(stderr_chunks)
        snap_init_session_id = init_session_id
        snap_init_tools = list(init_tools) if init_tools is not None else None
        snap_last_progress_ts = last_model_progress_ts
        snap_last_event_desc = last_event_desc
        snap_stream_event_count = stream_event_count
        snap_thinking_deltas = thinking_deltas
        snap_ping_count = ping_count
        snap_stall_idle_sec = stall_abort_idle_sec
        stream_metrics = {
            "elapsed_sec": round(end_ts - start_ts, 2),
            "first_stdout_sec": round(first_stdout_ts - start_ts, 2) if first_stdout_ts is not None else None,
            "first_stream_event_sec": (
                round(first_stream_event_ts - start_ts, 2) if first_stream_event_ts is not None else None
            ),
            "last_model_progress_sec": round(last_model_progress_ts - start_ts, 2),
            "last_stderr_sec": round(last_stderr_ts - start_ts, 2) if last_stderr_ts is not None else None,
            "last_stream_ping_sec": (
                round(last_stream_ping_ts - start_ts, 2) if last_stream_ping_ts is not None else None
            ),
            "result_sec": round(result_ts - start_ts, 2) if result_ts is not None else None,
            "stream_event_count": stream_event_count,
            "ping_count": ping_count,
            "thinking_deltas": thinking_deltas,
            "text_deltas": text_deltas,
            "tool_deltas": tool_deltas,
            "last_event": last_event_desc,
            "final_phase": phase,
            "stalled": stalled,
            "stall_reason": stall_reason,
            "timed_out": timed_out,
            "init_tools": snap_init_tools,
        }

    rc = proc.returncode if proc.returncode is not None else 1

    parsed = _parse_claude_json(raw_stdout)
    if not parsed["session_id"] and snap_init_session_id:
        parsed["session_id"] = snap_init_session_id
    if not parsed["completed"]:
        if stalled:
            idle_reported = int(
                snap_stall_idle_sec if snap_stall_idle_sec is not None else max(0.0, end_ts - snap_last_progress_ts)
            )
            parsed["is_error"] = True
            parsed["result"] = (
                f"Claude Code CLI stream stalled with no model progress for "
                f"{idle_reported}s "
                f"(stall_timeout={effective_stall}s, session_id={parsed.get('session_id') or 'none'}, "
                f"last_event={snap_last_event_desc}, events={snap_stream_event_count}, "
                f"thinking_deltas={snap_thinking_deltas}, pings={snap_ping_count}). "
                "You can resume with --resume-session if partial work was saved."
            )
        elif timed_out:
            parsed["is_error"] = True
            parsed["result"] = (
                f"Claude Code CLI timed out after {timeout_sec}s "
                f"(session_id={parsed.get('session_id') or 'none'}, "
                f"last_event={snap_last_event_desc}, events={snap_stream_event_count}). "
                "You can resume with --resume-session if partial work was saved."
            )

    parsed["stalled"] = stalled
    parsed["stall_reason"] = stall_reason
    parsed["stream_metrics"] = stream_metrics
    parsed["init_tools"] = snap_init_tools
    return rc, raw_stdout, raw_stderr, parsed, timed_out




def _load_swarm_quotas(
    swarm_models_json: str | None, swarm_models_file: str | None
) -> dict | None:
    if swarm_models_file:
        raw_text = Path(swarm_models_file).expanduser().read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        return payload.get("quotas", payload) if isinstance(payload, dict) else None
    if swarm_models_json:
        payload = json.loads(swarm_models_json)
        return payload.get("quotas", payload) if isinstance(payload, dict) else None
    return None


def _eval_antigravity_opus_quota(quotas: dict | None, opus_model: str) -> tuple[bool, str, bool]:
    """Return (opus_available, remaining_label, quota_checked)."""
    if quotas is None:
        return True, "unchecked", False
    opus_q = quotas.get(opus_model) or {}
    rem = str(opus_q.get("quota_remaining", "")).strip()
    has_credits = bool(opus_q.get("quota_note"))
    available = bool(opus_q) and (rem != "0%" or has_credits)
    return available, (rem or "unavailable"), True


def _resolve_claude_fallback_target(
    workdir: Path,
    quotas: dict | None,
    opus_model: str,
    carbon_model: str,
) -> tuple[int, str, str]:
    """Choose Tier 2 (Antigravity Opus) if available, otherwise Tier 3 (Gemini Carbon)."""
    if quotas is not None:
        opus_ok, _, _ = _eval_antigravity_opus_quota(quotas, opus_model)
        if opus_ok:
            return 2, opus_model, "SPAWN_SWARM_OPUS_ARCHITECT"
        return 3, carbon_model, "FALLBACK_TO_CARBON_ARCHITECT"

    _, state = _try_load_state(workdir)
    if isinstance(state, dict):
        active_routing = state.get("active_routing") or {}
        arch = active_routing.get("architect_lead") or {}
        nxt = arch.get("next_fallback_model")
        if nxt == carbon_model:
            return 3, carbon_model, "FALLBACK_TO_CARBON_ARCHITECT"
    return 2, opus_model, "SPAWN_SWARM_OPUS_ARCHITECT"




def _git_flag(workdir: Path) -> list[str]:
    return [] if get_git_dir(workdir) is not None else ["--skip-git-repo-check"]


def _format_plan_template(goal: str, lead_model: str, workdir: Path, harness: str) -> str:
    frontend = f"Gemini (`{DEFAULT_CARBON_MODEL}`)"
    backend = f"Codex (auto-fallback `{DEFAULT_NEON_MODEL}`)"
    review = f"Codex cross-review (`ccg_runner.py codex-review`, auto-fallback `{DEFAULT_NEON_MODEL}`)"
    if harness != "antigravity":
        chains = _effective_topology(harness, workdir)
        frontend = " -> ".join(chains["frontend_and_context"])
        backend = " -> ".join(chains["backend_and_review"])
        review = "Cross-review by " + " -> ".join(chains.get("review", chains["backend_and_review"]))
    return (
        f"# CCG Workflow Plan\n\n"
        f"- **Goal**: {goal}\n"
        f"- **Workdir**: `{workdir}`\n"
        f"- **Initial Lead Model**: `{lead_model}`\n"
        f"- **Created**: {now_iso()}\n\n"
        f"## 1. Architecture & Shared Interfaces\n"
        f"<!-- Define API schemas, shared types, file layout, and contracts here -->\n\n"
        f"## 2. Subtask Ownership (Disjoint Files)\n"
        f"| Subtask | Owner | Target Files (Exclusive) | Acceptance Criteria |\n"
        f"| :--- | :--- | :--- | :--- |\n"
        f"| `frontend-*` | {frontend} | _TBD_ | _TBD_ |\n"
        f"| `backend-*` | {backend} | _TBD_ | _TBD_ |\n\n"
        f"## 3. Quality & Cross-Review Gate\n"
        f"- [ ] {review}\n"
        f"- [ ] Lead audit & test verification\n"
    )


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def cmd_config(args: argparse.Namespace) -> int:
    """Show the effective configuration without reading account tokens or printing keys."""
    workdir = Path.cwd().resolve()
    env, active_proxy = build_codex_env()
    binaries = {}
    for name, finder in (
        ("claude", lambda: find_claude_binary(workdir)[0]),
        ("codex", lambda: find_codex_binary(workdir)[0]),
        ("gemini_api", lambda: _gemini_api_path(env, workdir)),
    ):
        try:
            binaries[name] = finder()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            binaries[name] = None
    config = {
        "version": _version(),
        **_harness_info(args, workdir),
        "paths": {
            "scratch_dir": str(DEFAULT_SCRATCH_DIR),
            "ide_install_dir": str(IDE_INSTALL_DIR) if IDE_INSTALL_DIR else None,
            "gemini_api_env_file": str(GEMINI_API_ENV_FILE),
            "codex_policy_file": str(CODEX_PERSONAL_POLICY_FILE),
        },
        "proxy": active_proxy,
        "models": {
            "claude_cli": DEFAULT_CLAUDE_CLI_MODEL,
            "opus": DEFAULT_OPUS_MODEL,
            "carbon": DEFAULT_CARBON_MODEL,
            "neon": DEFAULT_NEON_MODEL,
            "helium": DEFAULT_HELIUM_MODEL,
            "codex_default": detect_default_codex_model(),
            "gemini_api": DEFAULT_GEMINI_API_MODEL,
            "gemini_api_review": DEFAULT_GEMINI_API_REVIEW_MODEL,
            "gemini_api_ping": DEFAULT_GEMINI_API_PING_MODEL,
        },
        "guards": {
            "codex_account": CODEX_ACCOUNT_GUARD,
            "claude_isolation": CLAUDE_ISOLATION_GUARD,
            "allow_external_gemini": _external_gemini_policy(workdir, default="auto"),
        },
        "show_email": SHOW_EMAIL,
        "claude_write_permission_mode": CLAUDE_WRITE_PERMISSION_MODE,
        "claude_sandbox": _claude_sandbox_config(),
        "binaries": binaries,
    }
    if any(_env_str(key) for key in ("CCG_CLAUDE_ISOLATION_GUARD", "CCG_REDACTION_STATE_DIR", "CCG_VAULT_FILE")):
        config["claude_isolation_guard"] = CLAUDE_ISOLATION_GUARD
        config["redaction_state_dir"] = str(_vault_path(workdir).parent)
        config["paths"]["redaction_state_dir"] = config["redaction_state_dir"]
    if args.json:
        print(json.dumps(config, ensure_ascii=False, indent=2))
    else:
        for key, value in config.items():
            if isinstance(value, dict):
                for name, item in value.items():
                    print(f"{key}.{name} = {item}")
            else:
                print(f"{key} = {value}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    workdir = resolve_workdir(args.workdir)
    env, active_proxy = build_codex_env()

    # Check Claude Code CLI (Lead Architect Tier 1)
    sandbox = _claude_sandbox_config()
    claude_info: dict = {
        "available": False,
        "login_ok": False,
        "sandbox": sandbox["mode"],
        "file_tools_enabled": sandbox["mode"] == "direct" or sandbox["file_tools"],
    }
    try:
        claude_bin, claude_ver = find_claude_binary(workdir)
        auth = check_claude_auth(claude_bin, env)
        claude_info.update({
            "available": True,
            "bin": claude_bin,
            "version": claude_ver,
            "login_ok": auth["logged_in"],
            "auth_method": auth.get("auth_method"),
            "subscription_type": auth.get("subscription_type"),
            "expires_at": auth.get("expires_at"),
            "detail": auth.get("detail"),
        })
    except Exception as exc:
        claude_info["error"] = str(exc)

    # Check Codex CLI (Backend & Cross-Review Tier 1)
    codex_bin = None
    codex_ver = None
    codex_login_ok = False
    codex_login_status = ""
    default_model = detect_default_codex_model()
    available_models = list_cached_codex_models()
    try:
        codex_bin, codex_ver = find_codex_binary(workdir)
        codex_login_ok, codex_login_status = _codex_login_status(codex_bin, env)
    except Exception as exc:
        codex_login_status = str(exc)

    # Check official gemini-api CLI (Auto-fallback for gemini-web offload & parallel review)
    gemini_env = _load_gemini_api_env(env)
    gemini_api_info: dict = {
        "available": False,
        "key_configured": bool(gemini_env.get("GEMINI_API_KEY")),
        "key_masked": _mask_secret(gemini_env.get("GEMINI_API_KEY", "")),
        "default_model": DEFAULT_GEMINI_API_MODEL,
    }
    try:
        g_bin, g_ver = find_gemini_api_binary(gemini_env, workdir)
        gemini_api_info["available"] = True
        gemini_api_info["bin"] = g_bin
        gemini_api_info["version"] = g_ver
    except Exception as exc:
        gemini_api_info["error"] = str(exc)

    codex_account = check_codex_personal_account()

    report: dict = {
        **_harness_info(args, workdir),
        "workdir": str(workdir),
        "active_proxy": active_proxy,
        "claude_cli": claude_info,
        "codex_bin": codex_bin,
        "codex_version": codex_ver,
        "login_ok": codex_login_ok,
        "login_status": codex_login_status,
        "codex_account": codex_account,
        "default_model": default_model,
        "available_models": available_models,
        "capabilities": _capabilities(workdir),
        "gemini_api_cli": gemini_api_info,
    }

    if args.ping:
        all_ok = True
        if claude_info.get("available") and claude_info.get("login_ok"):
            c_cmd = [
                claude_info["bin"],
                "-p",
                "--output-format",
                "json",
                "--no-session-persistence",
                "--permission-mode",
                "plan",
                "--tools",
                "",
                "--effort",
                "low",
                "Reply with CCG_CLAUDE_PING_OK only.",
            ]
            c_proc, c_timed_out = _capture_model(c_cmd, workdir, env, 120)
            c_parsed = _parse_claude_json(c_proc.stdout)
            c_ping_ok = (
                not c_timed_out
                and c_proc.returncode == 0
                and c_parsed["completed"]
                and not c_parsed["is_error"]
                and "CCG_CLAUDE_PING_OK" in c_parsed["result"]
            )
            report["claude_ping"] = {
                "ok": c_ping_ok,
                "exit_code": c_proc.returncode,
                "timed_out": c_timed_out,
                "session_id": c_parsed["session_id"],
                "result": c_parsed["result"],
                "total_cost_usd": c_parsed["total_cost_usd"],
                "stderr": c_proc.stderr.strip() if not c_ping_ok else "",
            }
            all_ok = all_ok and c_ping_ok

        if codex_bin and codex_login_ok and codex_account["ok"]:
            cmd = [
                codex_bin,
                "exec",
                "--ignore-user-config",
                "-m",
                default_model,
                "-c",
                'model_reasoning_effort="low"',
                "--ephemeral",
                "--skip-git-repo-check",
                "-s",
                "read-only",
                "--json",
                "Reply with CCG_PING_OK only.",
            ]
            ping_proc, timed_out = _capture_model(cmd, workdir, env, 120)
            parsed = _parse_codex_jsonl(ping_proc.stdout)
            ping_ok = (
                ping_proc.returncode == 0 and parsed["completed"] and not parsed["failed"]
                and "CCG_PING_OK" in parsed["agent_message"]
            )
            report["ping"] = {
                "ok": ping_ok,
                "exit_code": 0 if ping_ok else 1,
                "child_exit_code": ping_proc.returncode,
                "reason": "timeout" if timed_out else None,
                "thread_id": parsed["thread_id"],
                "agent_message": parsed["agent_message"],
                "usage": parsed["usage"],
                "errors": parsed["errors"],
                "stderr": ping_proc.stderr.strip() if not ping_ok else "",
            }
            all_ok = all_ok and ping_ok

        if gemini_api_info.get("available") and gemini_api_info.get("key_configured"):
            g_cmd = [
                gemini_api_info["bin"],
                "generate",
                "Reply with CCG_GEMINI_API_PING_OK only.",
                "-m",
                DEFAULT_GEMINI_API_PING_MODEL,
                "--stream=false",
                "-o",
                "json",
            ]
            g_proc, g_timed_out = _capture_model(g_cmd, workdir, gemini_env, 60)
            g_payload = _extract_first_json_object(g_proc.stdout) or {}
            g_text = _extract_gemini_api_text(g_payload)
            g_ping_ok = not g_timed_out and g_proc.returncode == 0 and "CCG_GEMINI_API_PING_OK" in g_text
            report["gemini_api_ping"] = {
                "ok": g_ping_ok,
                "model": DEFAULT_GEMINI_API_PING_MODEL,
                "exit_code": g_proc.returncode,
                "timed_out": g_timed_out,
                "interaction_id": g_payload.get("id"),
                "reply": g_text,
                "usage": g_payload.get("usage"),
                "stderr": g_proc.stderr.strip() if not g_ping_ok else "",
            }
            all_ok = all_ok and g_ping_ok

        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if all_ok else 1

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if (claude_info.get("login_ok") or codex_login_ok) else 1


def _gemini_or_host(workdir: Path, review: bool = False) -> tuple[str, str]:
    """Only route to a Gemini API command that can actually run."""
    if not _external_gemini_allowed(workdir, review=review):
        return "host", "host"
    try:
        env = _load_gemini_api_env(os.environ.copy())
        if env.get("GEMINI_API_KEY", "").strip():
            _gemini_api_path(env, workdir)
            return "gemini-api", DEFAULT_GEMINI_API_REVIEW_MODEL if review else DEFAULT_GEMINI_API_MODEL
    except OSError:
        pass
    return "host", "host"


def _codex_route_status(workdir: Path, snapshot: dict | None, retry: bool, env: dict[str, str]) -> tuple[bool, str]:
    auth_source = _codex_auth_source()
    if not auth_source:
        return False, "codex_not_logged_in"
    cooldown = _cooldown(snapshot, "codex", retry)
    if cooldown is not None:
        return False, f"codex_cooldown_active ({cooldown.get('reason')})"
    try:
        codex_bin, _ = find_codex_binary(workdir)
        if auth_source == "auth.json" and not _codex_login_status(codex_bin, env)[0]:
            return False, "codex_not_logged_in"
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        return False, f"codex_unavailable ({exc})"
    account = check_codex_personal_account()
    if not account["ok"]:
        return False, account["reason"]
    email = account.get("email") or "personal"
    plan = account.get("access_plan_type") or account.get("id_plan_type") or "personal"
    return True, f"codex_cli_ready ({email}/{plan})"


def cmd_route(args: argparse.Namespace) -> int:
    """Select engines from the current harness's priority chains."""
    workdir = resolve_workdir(args.workdir)
    info = _harness_info(args, workdir)
    harness = info["harness"]
    _, snapshot = _try_load_state(workdir)
    topology = _effective_topology(harness, workdir)
    antigravity = harness == "antigravity"
    codex_offline = harness == "codex" and _env_str("CODEX_SANDBOX_NETWORK_DISABLED").lower() in (
        "1", "true", "yes",
    )
    env, _ = build_codex_env()

    if antigravity:
        quotas = _load_swarm_quotas(args.swarm_models_json, args.swarm_models_file)
        opus_available, opus_rem, quota_checked = _eval_antigravity_opus_quota(quotas, args.opus_model)
        frontend_engine, frontend_selected = "carbon", args.carbon_model
        backend_fallback = ("swarm-neon", args.neon_model)
    else:
        quota_checked = False
        frontend_engine, frontend_selected = ("host", "host") if codex_offline else _gemini_or_host(workdir)
        backend_fallback = (frontend_engine, frontend_selected)

    claude_isolated, isolation_triggers = _check_claude_isolation_policy(
        workdir, args.goal, force_isolate=args.isolate_claude, policy=args.claude_policy,
    )

    # --- Lead Architect 3-Tier Priority Chain ---
    # Tier 1: Local Claude Code CLI (claude-cli) — BLOCKED if claude_isolated (CN/IP/SSH guard)
    # Tier 2: Antigravity built-in Claude Opus
    # Tier 3: Gemini Carbon
    claude_cli_ready = False
    if harness == "claude-code" or codex_offline:
        lead_tier = 2 if codex_offline else 1
        lead_engine = lead_selected = "host"
        lead_downgraded = codex_offline
        next_fallback = None
        lead_reason = "codex_sandbox_network_disabled" if codex_offline else "claude_code_host"
    elif claude_isolated:
        lead_tier = 3 if antigravity else 2
        lead_engine = "carbon" if antigravity else "host"
        lead_selected = args.carbon_model if antigravity else "host"
        lead_downgraded = True
        next_fallback = None
        lead_reason = (
            f"claude_cli_isolated_cn_or_ip ({', '.join(isolation_triggers[:4])}) "
            f"-> gemini_handles_cn_ip_ops ({args.carbon_model})"
        ) if antigravity else "claude_cli_isolated -> host"
    else:
        claude_cooldown = _cooldown(snapshot, "claude", args.retry_claude)
        if claude_cooldown is not None:
            claude_cli_status_msg = f"claude_cli_cooldown_active ({claude_cooldown.get('reason')})"
        else:
            try:
                claude_bin, _ = find_claude_binary(workdir)
                auth = check_claude_auth(claude_bin, env)
                claude_cli_ready = bool(auth.get("logged_in"))
                claude_cli_status_msg = (
                    f"claude_cli_ready ({auth.get('detail')})"
                    if claude_cli_ready
                    else f"claude_cli_not_logged_in ({auth.get('detail')})"
                )
            except Exception as exc:
                claude_cli_ready = False
                claude_cli_status_msg = f"claude_cli_unavailable ({exc})"

        if claude_cli_ready:
            lead_tier = 1
            lead_engine = DEFAULT_CLAUDE_CLI_ENGINE
            lead_selected = DEFAULT_CLAUDE_CLI_ENGINE
            lead_downgraded = False
            next_fallback = (args.opus_model if opus_available else args.carbon_model) if antigravity else "host"
            lead_reason = claude_cli_status_msg
        elif not antigravity:
            lead_tier = 2
            lead_engine = lead_selected = "host"
            lead_downgraded = True
            next_fallback = None
            lead_reason = f"{claude_cli_status_msg} -> host"
        elif opus_available:
            lead_tier = 2
            lead_engine = "swarm-opus"
            lead_selected = args.opus_model
            lead_downgraded = True
            next_fallback = args.carbon_model
            lead_reason = (
                f"{claude_cli_status_msg} -> tier2_antigravity_opus ({opus_rem})"
            )
        else:
            lead_tier = 3
            lead_engine = "carbon"
            lead_selected = args.carbon_model
            lead_downgraded = True
            next_fallback = None
            lead_reason = (
                f"{claude_cli_status_msg} & opus_quota_insufficient ({opus_rem}) "
                f"-> tier3_{args.carbon_model}"
            )

    # Codex hosts do their own backend work and select an independent reviewer.
    review = {}
    if harness == "codex":
        backend_engine = backend_selected = "host"
        backend_downgraded = False
        backend_reason = lead_reason if codex_offline else "codex_host"
        if codex_offline:
            review = {"review_engine": "host", "review_selected": "host", "review_reason": lead_reason}
        elif claude_cli_ready:
            review = {"review_engine": "claude-cli", "review_selected": args.claude_model}
        else:
            engine, model = _gemini_or_host(workdir, review=True)
            review = {"review_engine": engine, "review_selected": model}
    else:
        ready, backend_reason = _codex_route_status(workdir, snapshot, args.retry_codex, env)
        backend_downgraded = not ready
        if ready:
            backend_engine, backend_selected = "codex-cli", detect_default_codex_model()
        else:
            backend_engine, backend_selected = backend_fallback
        if "review" in topology:
            engine, model = (backend_engine, backend_selected) if ready else _gemini_or_host(workdir, review=True)
            review = {"review_engine": engine, "review_selected": model}

    lead_reason = _mask_emails(lead_reason)
    routing = {
        **info,
        "topology": topology,
        "workdir": str(workdir),
        "quota_checked": quota_checked,
        "claude_cli_isolated": claude_isolated,
        "cn_policy_triggers": isolation_triggers,
        "architect_lead": {
            "priority_chain": [
                DEFAULT_CLAUDE_CLI_ENGINE, args.opus_model, args.carbon_model,
            ] if antigravity else topology["architect_lead"],
            "primary": topology["architect_lead"][0],
            "secondary": args.opus_model if antigravity else None,
            "fallback": args.carbon_model if antigravity else None,
            "tier": lead_tier,
            "engine": lead_engine,
            "selected": lead_selected,
            "cli_model": args.claude_model,
            "next_fallback_model": next_fallback,
            "downgraded": lead_downgraded,
            "reason": lead_reason,
        },
        "backend_and_review": {
            **review,
            "primary": topology["backend_and_review"][0],
            "fallback": args.neon_model if antigravity else None,
            "engine": backend_engine,
            "selected": backend_selected,
            "downgraded": backend_downgraded,
            "reason": _mask_emails(backend_reason),
        },
        "frontend_and_context": {
            "engine": frontend_engine,
            "selected": frontend_selected,
            "fallback": DEFAULT_HELIUM_MODEL if antigravity else None,
            **({"reason": lead_reason} if codex_offline else {}),
        },
    }

    routing["capabilities"] = _capabilities(workdir)
    if snapshot is not None:
        review_fallback = ("host", "host") if codex_offline else _gemini_or_host(workdir, review=True)

        def record(state):
            # Re-read quota after probing. A probe can overlap a task which
            # starts a cooldown. Authentication alone does not end that cooldown.
            if args.retry_claude and claude_cli_ready:
                observed = snapshot.get("claude_quota") or {}
                if not _active_cooldown(observed, "claude"):
                    _apply_quota_result(state, "claude", "ok", None, observed)
                if state.get("claude_quota") != observed and _cooldown(state, "claude"):
                    if antigravity:
                        model = args.opus_model if opus_available else args.carbon_model
                        engine, tier = ("swarm-opus", 2) if opus_available else ("carbon", 3)
                    else:
                        engine = model = "host"
                        tier = 2
                        review_engine, review_model = review_fallback
                        routing["backend_and_review"].update(review_engine=review_engine, review_selected=review_model)
                    routing["architect_lead"].update(
                        engine=engine, selected=model, tier=tier, downgraded=True,
                        next_fallback_model=args.carbon_model if engine == "swarm-opus" else None,
                        reason="claude_cli_cooldown_active",
                    )
            if args.retry_codex and backend_engine == "codex-cli":
                observed = snapshot.get("codex_quota") or {}
                if not _active_cooldown(observed, "codex"):
                    _apply_quota_result(state, "codex", "ok", None, observed)
                if state.get("codex_quota") != observed and _cooldown(state, "codex"):
                    engine, model = backend_fallback
                    routing["backend_and_review"].update(engine=engine, selected=model, downgraded=True,
                                                       reason="codex_cooldown_active")
                    if "review" in topology:
                        review_engine, review_model = review_fallback
                        routing["backend_and_review"].update(review_engine=review_engine, review_selected=review_model)
            lead = routing["architect_lead"]
            if state.get("lead_model") != lead["selected"]:
                state.setdefault("model_switches", []).append({
                    "from": state.get("lead_model"), "to": lead["selected"],
                    "reason": lead["reason"], "switched_at": now_iso(),
                })
                state["lead_model"] = lead["selected"]
            if args.claude_policy == "redact":
                state.update(claude_cli_isolated=False, cn_policy_triggers=[])
                state.pop("cn_gemini_only", None)
            state["active_routing"] = {**routing, "state_saved": True}

        routing.update(_state_result(_update_workflow(workdir, snapshot, record)))
    return _emit(routing)


def _archive_workflow(archive: Path, paths: list[Path]) -> None:
    if archive.parent.is_symlink() or archive.is_symlink():
        raise RunnerError(1, "unsafe_archive_path")
    archive.mkdir(parents=True, exist_ok=True)
    for path in paths:
        target = archive / path.name
        if target.exists() or target.is_symlink():
            raise RunnerError(1, "archive_already_exists", archive_path=str(archive))
    moved = []
    try:
        for path in paths:
            target = archive / path.name
            path.rename(target)
            moved.append((target, path))
    except OSError:
        for target, path in reversed(moved):
            target.rename(path)
        raise


def cmd_init(args: argparse.Namespace) -> int:
    from ccg_roles import reset_role_assignments_for_init
    from ccg_state import generate_workflow_id

    workdir = resolve_workdir(args.workdir)
    state_path, snapshot = _try_load_state(workdir)
    ccg_dir = ensure_ccg_dir(workdir)
    plan_path = ccg_dir / "plan.md"
    goal = Path(args.goal_file).expanduser().read_text(encoding="utf-8") if args.goal_file else args.goal
    info = _harness_info(args, workdir)
    harness = info["harness"]
    lead_model = args.lead_model or TOPOLOGIES[harness]["architect_lead"][0]
    isolated, triggers = _check_claude_isolation_policy(
        workdir, goal, force_isolate=args.isolate_claude, policy=args.claude_policy,
    )
    if isolated and lead_model == DEFAULT_CLAUDE_CLI_ENGINE:
        lead_model = DEFAULT_CARBON_MODEL if harness == "antigravity" else "host"
    result = {}

    def initialize(state):
        if (state or state_path.exists()) and not args.force and (
            not state.get("session_only") and state.get("status") != "completed"
        ):
            raise RunnerError(1, "active_workflow", workflow_id=state.get("workflow_id"))
        policy = (_saved_external_gemini_policy(workdir) if not state else None) or "off"
        roles = reset_role_assignments_for_init(state, role_policy=args.role_policy)
        artifacts = [*ccg_dir.glob("goal*"), *ccg_dir.glob("decisions*"),
                     plan_path, ccg_dir / "notes.md", ccg_dir / "reviews"]
        paths = [path for path in artifacts if path.exists() or path.is_symlink()]
        if state or any(path.is_symlink() or path.is_file() or next(path.iterdir(), None) for path in paths):
            archive = ccg_dir / "runs" / sanitize_id(state.get("workflow_id") or generate_workflow_id())
            _archive_workflow(archive, paths)
            result["archive_path"] = str(archive)
        (ccg_dir / "decisions").mkdir(exist_ok=True)
        (ccg_dir / "reviews").mkdir(exist_ok=True)
        if goal is not None:
            _atomic_write_text(ccg_dir / "goal.md", goal)
        _atomic_write_text(plan_path, _format_plan_template(goal or "", lead_model, workdir, harness))
        state.clear()
        state.update(
            **roles, workflow_id=generate_workflow_id(), harness=harness, created_at=now_iso(),
            workdir=str(workdir), goal=goal or "", lead_model=lead_model, claude_cli_isolated=isolated,
            cn_policy_triggers=triggers, model_switches=[], status="in_progress", current_phase="1_analyze",
            subtasks={}, claude_sessions={}, claude_quota={"exhausted": False},
            codex_sessions={}, codex_quota={"exhausted": False}, notes=[],
            **_gemini_policy_fields(policy),
        )

    saved = _update_workflow(workdir, snapshot, initialize, allow_missing=True)
    _require_saved(saved)
    state = saved["state"]
    return _emit({
        "ok": True, **info, **result, "workflow_id": state["workflow_id"], "workdir": str(workdir),
        "state_path": str(state_path), "plan_path": str(plan_path), "lead_model": lead_model,
        "current_phase": state["current_phase"], "role_policy": state["role_policy"],
        "external_gemini_policy": state["external_gemini_policy"],
    })

def _parse_subtask_spec(spec: str) -> tuple[str, str, str | None, str | None]:
    parts = spec.split(":", 3)
    if len(parts) < 2 or not parts[0].strip():
        raise ValueError(f"Invalid --subtask '{spec}'. Expected NAME:STATUS[:OWNER[:SUMMARY]]")
    name = parts[0].strip()
    status = parts[1].strip()
    if status not in VALID_SUBTASK_STATUSES:
        raise ValueError(
            f"Invalid subtask status '{status}'. Allowed: {', '.join(VALID_SUBTASK_STATUSES)}"
        )
    owner = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else None
    summary = parts[3].strip() if len(parts) >= 4 and parts[3].strip() else None
    return name, status, owner, summary


def cmd_checkpoint(args: argparse.Namespace) -> int:
    from ccg_state import evaluate_completion_gate, list_pending_decisions

    workdir = resolve_workdir(args.workdir)
    _, snapshot = load_state(workdir)
    specs = [_parse_subtask_spec(spec) for spec in args.subtask or []]
    review = _validated_review_file(workdir, args.promote_review) if args.promote_review else None

    def checkpoint(state):
        ts = now_iso()
        if args.phase:
            state["current_phase"] = args.phase
        if args.status:
            state["status"] = args.status
        if args.lead_model and args.lead_model != state.get("lead_model"):
            state.setdefault("model_switches", []).append({
                "from": state.get("lead_model"), "to": args.lead_model,
                "reason": "checkpoint_update", "switched_at": ts,
            })
            state["lead_model"] = args.lead_model
        for name, status, owner, summary in specs:
            task = state.setdefault("subtasks", {}).setdefault(name, {})
            task.update(status=status, updated_at=ts, fallback_pending=status == "fallback_pending")
            if owner is not None:
                task["owner"] = owner
            else:
                task.setdefault("owner", "unassigned")
            if summary is not None:
                task["summary"] = summary
        for note in args.note or []:
            if note.strip():
                state.setdefault("notes", []).append(f"[{ts}] {note.strip()}")
        if args.phase == "5_done" or args.status == "completed":
            gate = evaluate_completion_gate(state, workdir)
            blocked = {item.get("task_id") for item in gate["blockers"] if item["type"] == "subtask"}
            for task_id, task in state.get("subtasks", {}).items():
                if task.get("fallback_pending") and task_id not in blocked:
                    gate["blockers"].append({"type": "subtask", "task_id": task_id, "status": "fallback_pending"})
            if gate["blockers"]:
                raise RunnerError(2, "completion_blocked", can_complete=False, blockers=gate["blockers"])
            state.update(current_phase="5_done", status="completed")
        elif list_pending_decisions(workdir):
            state["status"] = "waiting_user"
        if review is not None:
            _atomic_write_text(workdir / ".ccg" / "reviews" / "latest.md", review)

    saved = _update_workflow(workdir, snapshot, checkpoint)
    _require_saved(saved)
    state = saved["state"]
    _mask_state_accounts(state)
    return _emit(state)

def cmd_status(args: argparse.Namespace) -> int:
    workdir = resolve_workdir(args.workdir)
    state_path = workdir / ".ccg" / "workflow_state.json"
    if not state_path.exists():
        print("NO_ACTIVE_CCG_WORKFLOW")
        return 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    from ccg_state import list_pending_decisions

    pending = list_pending_decisions(workdir)
    if pending:
        state["pending_decision_data"] = pending[0]
        state["pending_decisions"] = pending
    decisions_md = workdir / ".ccg" / "decisions.md"
    if (notes := decisions_md.with_name("notes.md")).is_file():
        state["notes_file"] = str(notes)
    if decisions_md.exists():
        state["decisions_file"] = str(decisions_md)
    _mask_state_accounts(state)
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0


def _gemini_decision(answers: dict) -> str | None:
    """Prefer structured choices. Free text can only grant an explicit scope."""
    explicit = {
        "off": "off", "none": "off", "false": "off", "0": "off",
        "review_only": "review_only", "all": "all", "true": "all", "1": "all",
    }
    for key in ("external_gemini_policy", "external_gemini_allowed"):
        value = answers.get(key)
        if isinstance(value, (str, bool, int)):
            policy = explicit.get(str(value).strip().lower())
            if policy:
                return policy

    # Check every denial before any grant. Word boundaries keep "offload" distinct from "off".
    values = [
        str(value).strip().lower() for key, value in answers.items()
        if key.lower().startswith(("gemini", "external_gemini")) and isinstance(value, (str, bool, int))
    ]
    if any(re.search(
        r"^0$|不(?:希望|要|能|需要)|不(?:再|想|做)?(?:启用|使用|用|允许|开启|审查|审阅|交叉|授权|分流|调用|外发|发送)|"
        r"未启用|禁止|禁用|关闭|跳过|拒绝|否|(?:仅|只)在?本地|"
        r"(?<![a-z])(?:local[ -]only|do not send|no external)(?![a-z])|"
        r"(?<![a-z])(?:skip|off|deny|denied|disabled?|disallow(?:ed)?|none|false|no|not|never|"
        r"without|cannot|don['’]t|opt[ -]?out)(?![a-z])",
        text,
    ) for text in values):
        return "off"
    limited = [text for text in values if re.search(r"仅|只|(?<![a-z])(?:only|limited)(?![a-z])", text)]
    if limited:
        review = r"(?<![a-z])review(?![a-z])|交叉|审查|审阅"
        return "review_only" if all(re.search(review, text) for text in limited) else "off"
    if any(re.fullmatch(r"research\s*(?:\+|and)\s*review", text) for text in values):
        return "review_only"
    if any(explicit.get(text) == "all" or re.fullmatch(
        r"(?:(?:全面启用|全面使用|全部启用)(?:外部)?\s*(?:gemini\s*(?:分流)?)?|full\s+offload|enable\s+all)[。.!！]?",
        text,
    ) for text in values):
        return "all"
    return None


def _record_external_gemini_decision(ccg_dir: Path, state: dict | None, answers: dict | None) -> None:
    policy = _gemini_decision(answers or {})
    if policy is not None:
        if state is None:
            atomic_write_json(ccg_dir / "external_gemini_policy.json", _gemini_policy_fields(policy))
        else:
            state.update(_gemini_policy_fields(policy))


def cmd_decide(args: argparse.Namespace) -> int:
    from ccg_roles import format_roles_markdown, merge_role_assignments
    from ccg_state import (
        _materialize_legacy_pending, _sync_pending_mirror, generate_workflow_id,
        legacy_pending_path, list_pending_decisions, pending_dir,
    )

    workdir = resolve_workdir(args.workdir)
    _, snapshot = _try_load_state(workdir)
    ccg_dir = ensure_ccg_dir(workdir)
    try:
        raw = Path(args.answer_file).expanduser().read_text(encoding="utf-8") if args.answer_file else args.answer_json
        answers = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(answers, dict):
            raise ValueError
        raw_roles = (Path(args.roles_file).expanduser().read_text(encoding="utf-8")
                     if args.roles_file else args.roles_json)
        incoming = json.loads(raw_roles) if raw_roles is not None else None
        if raw_roles is not None and (not isinstance(incoming, dict) or not incoming):
            raise ValueError
    except (OSError, ValueError):
        raise RunnerError(2, "invalid_decision_json") from None
    if args.external_gemini is not None:
        answers["external_gemini_policy"] = args.external_gemini
    notes = [note.strip() for note in args.note or [] if note.strip()]
    if args.btw and (args.decision_id or incoming is not None or not (notes or answers)):
        raise RunnerError(2, "invalid_btw_arguments")
    if raw is not None and not answers and not args.confirm_recommended:
        raise RunnerError(2, "confirm_recommended_required")
    known_models = (set(list_cached_codex_models()) or None) if incoming is not None else None
    result = {}

    def record(state):
        queue = list_pending_decisions(workdir)
        ids = [item["id"] for item in queue]
        pending = None
        answer_pending = not args.btw and (
            (incoming is None and args.external_gemini is None) or args.decision_id is not None
            or raw is not None or args.confirm_recommended
        )
        if answer_pending:
            if args.decision_id:
                pending = next((item for item in queue if item["id"] == args.decision_id), None)
                if pending is None:
                    raise RunnerError(2, "unknown_decision_id", pending_ids=ids)
            elif len(queue) > 1:
                raise RunnerError(2, "decision_id_required", pending_ids=ids)
            elif queue:
                pending = queue[0]
            if not answers and not args.confirm_recommended and (pending or not notes):
                raise RunnerError(2, "confirm_recommended_required")

        policy = _gemini_decision(answers)
        warnings = []
        if incoming is not None:
            if not state:
                state.update(workflow_id=generate_workflow_id(), session_only=True, status="in_progress")
            effective = _restrict_gemini_policy(policy or _saved_external_gemini_policy(workdir) or "all")
            state_fields, warnings = merge_role_assignments(
                state, incoming, source=args.source if args.source != "user" else "user_decision",
                external_gemini_authorized=effective != "off", known_codex_models=known_models,
            )
            for role, spec in state_fields["role_assignments"].items():
                if spec["engine"] == "gemini-api" and effective == "review_only" and role.split(".")[0] != "review":
                    raise RunnerError(2, "external_gemini_unauthorized", role=role)
            state.update(state_fields)
        _record_external_gemini_decision(ccg_dir, state if state else None, answers)
        if args.btw:
            lines = notes + ([f"Context: `{json.dumps(answers, ensure_ascii=False)}`"] if answers else [])
            file = _append_notes(ccg_dir, f"BTW User Constraint ({args.source})", lines)
            if state:
                state.setdefault("notes", []).extend(f"[{now_iso()}] [BTW] {note}" for note in notes)
            result.update(recorded=True, mode="btw", source=args.source, notes_file=str(file), notes=notes)
        else:
            source = pending.get("source") if pending else args.source
            task_id = pending.get("task_id") if pending else None
            session = pending.get("session_id") if pending else None
            thread = pending.get("thread_id") if pending else None
            heading = f"User Decision ({source} / {task_id})" if pending else f"User Decision ({source})"
            body = [f"- **Topic**: {pending['summary']}"] if pending and pending.get("summary") else []
            body.extend(f"- **{key}**: {value}" for key, value in answers.items())
            body.extend(f"- **Constraint**: {note}" for note in notes)
            if incoming is not None:
                body.append(format_roles_markdown(state["role_assignments"], state["role_assignment_meta"]))
            if not body:
                body.append("- Confirmed by user (proceed with recommended plan).")
            dec_md = _append_decisions_md(ccg_dir, heading, body)
            prompt = None
            if pending:
                dec_id = pending["id"]
                archived = {**pending, "resolved_at": now_iso(), "answers": answers, "notes": notes}
                atomic_write_json(ccg_dir / "decisions" / f"resolved_{dec_id}.json", archived)
                if session or thread:
                    prompt = ccg_dir / "decisions" / f"resume_{dec_id}_prompt.txt"
                    _atomic_write_text(prompt, "\n".join([
                        "The user has answered your escalation question(s).", "", *body, "",
                        f"Full decision log: `{dec_md}`.",
                        "Continue the task using these confirmed decisions. Emit <CCG_DECISION> for another blocking choice.", "",
                    ]))
                queue.remove(pending)
                # Use the queue primitives inside this state transaction. The
                # public resolve helper takes its own lock.
                _materialize_legacy_pending(workdir, queue)
                _sync_pending_mirror(workdir, queue)
                (pending_dir(workdir) / f"{dec_id}.json").unlink(missing_ok=True)
            if state:
                if queue:
                    state.update(status="waiting_user", pending_decision=str(legacy_pending_path(workdir)))
                else:
                    if state.get("status") == "waiting_user":
                        state["status"] = "in_progress"
                    state.pop("pending_decision", None)
                state["english_sync_required"] = True
                summary = notes[0] if notes else (pending or {}).get("summary", "User decision recorded")
                state.setdefault("notes", []).append(f"[{now_iso()}] Decision resolved: {summary}")
            next_action = "CONTINUE_WORKFLOW"
            if source == "claude-cli" and session:
                next_action = "RESUME_CLAUDE_EXEC"
            elif source in ("codex-cli", "codex-review") and thread:
                next_action = "RESUME_CODEX_EXEC"
            result.update(recorded=True, mode="decision", decisions_file=str(dec_md), source=source,
                          task_id=task_id, session_id=session, thread_id=thread, next_action=next_action,
                          resume_prompt_file=str(prompt) if prompt else None, resolved_pending=pending is not None,
                          pending_ids=[item["id"] for item in queue], warnings=warnings,
                          english_sync_required=True)
        if not state:
            # Preserve the pre-init policy and notes without creating a workflow.
            raise _NoStateWrite({"saved": True})

    saved = _update_workflow(workdir, snapshot, record, allow_missing=True)
    _require_saved(saved)
    return _emit(result)

def cmd_resume(args: argparse.Namespace) -> int:
    workdir = resolve_workdir(args.workdir)
    _, snapshot = load_state(workdir)
    harness, harness_reason = _detect_harness(args.harness, workdir)
    state = snapshot
    if args.harness != "auto" or args.new_lead_model:
        def record(current):
            if args.harness != "auto":
                current["harness"] = args.harness
            if args.new_lead_model and args.new_lead_model != current.get("lead_model"):
                current.setdefault("model_switches", []).append({
                    "from": current.get("lead_model"), "to": args.new_lead_model,
                    "reason": args.reason or "quota_or_user_switch", "switched_at": now_iso(),
                })
                current["lead_model"] = args.new_lead_model

        saved = _update_workflow(workdir, snapshot, record)
        _require_saved(saved)
        state = saved["state"]

    git_status_text = "(not a git repository)"
    if get_git_dir(workdir) is not None:
        gproc = subprocess.run(
            ["git", "-C", str(workdir), "status", "--short"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=5,
            check=False,
        )
        git_status_text = gproc.stdout.strip() or "(clean working tree)"

    ccg_dir = workdir / ".ccg"
    plan_path = ccg_dir / "plan.md"
    task_files = sorted((ccg_dir / "tasks").glob("*.md")) if (ccg_dir / "tasks").exists() else []
    review_files = sorted((ccg_dir / "reviews").glob("*.md")) if (ccg_dir / "reviews").exists() else []

    _mask_state_accounts(state)
    switches = state.get("model_switches", [])
    switch_lines = [
        f"- `{s.get('from')}` -> `{s.get('to')}` ({s.get('reason')}, {s.get('switched_at')})"
        for s in switches
    ]

    subtasks = state.get("subtasks", {})
    subtask_rows = []
    next_candidates = []
    for name, info in subtasks.items():
        st = info.get("status", "pending")
        owner = info.get("owner", "-")
        tid = info.get("claude_session_id") or info.get("codex_thread_id") or "-"
        summary = (info.get("summary") or "").replace("|", "\\|")
        subtask_rows.append(f"| `{name}` | `{st}` | `{owner}` | `{tid}` | {summary} |")
        if st in ("running", "in_progress", "pending", "failed", "blocked", "partial", "incomplete", "fallback_pending"):
            next_candidates.append(f"`{name}` ({st}, owner={owner})")

    claude_sessions = state.get("claude_sessions", {})
    claude_q = state.get("claude_quota") or {}
    sessions = state.get("codex_sessions", {})
    cq = state.get("codex_quota") or {}
    phase = state.get("current_phase", "1_analyze")
    status = state.get("status", "in_progress")

    lines = [
        "# CCG Workflow Resume Brief",
        "",
        f"- **Workflow ID**: `{state.get('workflow_id')}`",
        f"- **Harness**: `{harness}` ({harness_reason})",
        f"- **Workdir**: `{workdir}`",
        f"- **Goal**: {state.get('goal')}",
        f"- **Status**: `{status}` | **Current Phase**: `{phase}`",
        f"- **Active Lead Model**: `{state.get('lead_model')}`",
        f"- **Claude Code CLI Quota Exhausted**: `{bool(claude_q.get('exhausted'))}`"
        + (f" (fallback: `{claude_q.get('fallback_model')}`)" if claude_q.get("exhausted") else ""),
        f"- **Codex Quota Exhausted**: `{bool(cq.get('exhausted'))}`"
        + (f" (fallback: `{cq.get('fallback_model')}`)" if cq.get("exhausted") else ""),
        f"- **Plan File**: `{plan_path}` ({'exists' if plan_path.exists() else 'missing'})",
        "",
        "## Model Switch History",
        *(switch_lines if switch_lines else ["- (none)"]),
        "",
        "## Subtasks",
    ]
    if subtask_rows:
        lines.extend(
            [
                "| Subtask | Status | Owner | Session / Thread ID | Summary |",
                "| :--- | :--- | :--- | :--- | :--- |",
                *subtask_rows,
            ]
        )
    else:
        lines.append("- (no subtasks recorded yet)")

    lines.extend(["", "## Saved Claude Code CLI Sessions (Ready for `claude-exec --resume-session`)"])
    if claude_sessions:
        lines.extend([f"- `{k}`: `{v}`" for k, v in claude_sessions.items()])
    else:
        lines.append("- (none)")

    lines.extend(["", "## Saved Codex Sessions (Ready for `codex-exec --resume-session`)"])
    if sessions:
        lines.extend([f"- `{k}`: `{v}`" for k, v in sessions.items()])
    else:
        lines.append("- (none)")

    lines.extend(
        [
            "",
            "## Artifacts on Disk",
            f"- Tasks ({len(task_files)}): "
            + (", ".join(f"`{p.name}`" for p in task_files[-10:]) if task_files else "(none)"),
            f"- Reviews ({len(review_files)}): "
            + (", ".join(f"`{p.name}`" for p in review_files[-10:]) if review_files else "(none)"),
            "",
            "## Git Working Tree Status",
            "```text",
            git_status_text,
            "```",
            "",
            "## Next Action Instructions",
        ]
    )

    if status == "completed" or phase == "5_done":
        lines.append(
            "- Workflow is already marked `completed` (`5_done`). Review `.ccg/reviews/latest.md` or start a new workflow with `init --force`."
        )
    else:
        lines.append(
            f"- Resume from phase `{phase}`. First read `{plan_path}` and relevant `.ccg/tasks/*.md` reports."
        )
        if next_candidates:
            lines.append("- Unfinished subtasks to continue: " + ", ".join(next_candidates))
        if harness != "antigravity":
            chains = _effective_topology(harness, workdir)
            lines.append(f"- Check `ccg_runner.py route --harness {harness}` before dispatching work.")
            lines.append("- Backend priority: " + " -> ".join(chains["backend_and_review"]))
            lines.append("- Review priority: " + " -> ".join(chains.get("review", chains["backend_and_review"])))
        elif phase in ("1_analyze", "2_plan"):
            lines.append(
                "- Finalize architecture & disjoint file ownership in `.ccg/plan.md`, checkpoint to `3_execute`, and dispatch Gemini + Codex (or Neon on exit code 42)."
            )
        elif phase == "3_execute":
            lines.append(
                f"- Finish pending/in-progress subtasks (use `--resume-session <thread_id>` for Codex, or dispatch `{DEFAULT_NEON_MODEL}` if Codex quota is exhausted), then proceed to `4_review`."
            )
        elif phase == "4_review":
            lines.append(
                f"- Run `ccg_runner.py codex-review` (or `{DEFAULT_NEON_MODEL}` reviewer if exit 42), inspect `.ccg/reviews/latest.md`, verify tests/builds, and mark `5_done` (`--status completed`)."
            )

    print("\n".join(lines))
    return 0


def _emit(data: dict, code: int = 0) -> int:
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return code


def _result(code, *, child_exit_code=None, started=False, resumable=False,
            status=None, reason=None, action=None, **fields):
    from ccg_state import build_result_checks

    return {
        "exit_code": code, "child_exit_code": child_exit_code, "started": started,
        "role": None, "requested_model": None, "requested_effort": None,
        "model_source": None, "reported_model": None, "assignment_revision": None,
        "resumable": resumable, "status": status or ("done" if code == 0 else "blocked"),
        "reason": reason, "action": action,
        "checks": build_result_checks(
            process="ok" if child_exit_code == 0 else "failed" if started else "skipped",
            model=("ok" if status in ("done", "blocked") else status or "ok") if started else "skipped",
        ),
        **fields,
    }


def _capture_model(cmd, workdir, env, timeout, prompt=None):
    options = {"stdin": subprocess.DEVNULL} if prompt is None else {"input": prompt}
    try:
        proc = subprocess.run(
            cmd, cwd=workdir, env=env, capture_output=True, timeout=_effective_timeout(timeout),
            encoding="utf-8", errors="replace", **options,
        )
    except subprocess.TimeoutExpired as exc:
        def as_text(value):
            return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""

        return subprocess.CompletedProcess(cmd, None, as_text(exc.stdout), as_text(exc.stderr)), True
    return proc, False


def _model_outcome(child, text, *, completed, failed=False, timed_out=False):
    if timed_out:
        return 1, "failed", "timeout"
    decision = completed and bool(_parse_ccg_decisions_and_btw(text)[0])
    if failed or (child != 0 and not (child == EXIT_NEEDS_USER_DECISION and decision)):
        return 1, "failed", "child_failed"
    if not completed or not text.strip():
        return 1, "incomplete", "missing_final_output"
    if decision:
        return EXIT_NEEDS_USER_DECISION, "blocked", "user_decision_required"
    return 0, "done", None


def _diagnostic_outcome(code, diagnostics, timed_out=False):
    from ccg_roles import classify_model_or_effort_error

    if timed_out or code in (0, EXIT_NEEDS_USER_DECISION):
        return None, None
    if classify_model_or_effort_error(diagnostics):
        return "invalid_model_or_effort", None
    quota = _quota_diagnostic(diagnostics)
    return ("quota_exhausted", quota) if quota else (None, None)


def _git(workdir: Path, *args):
    return subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(workdir), *args],
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=30,
    )


def _git_status_paths(workdir):
    try:
        root = _git(workdir, "rev-parse", "--show-toplevel")
        status = _git(workdir, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", ".")
    except (OSError, subprocess.SubprocessError):
        return None
    if root.returncode or status.returncode:
        return None
    top = Path(root.stdout.rstrip("\n"))
    result = {}
    rows = iter(status.stdout.split("\0"))
    for row in rows:
        if not row:
            continue
        kind, name = row[:2], row[3:]
        names = [name, next(rows, "")] if "R" in kind or "C" in kind else [name]
        for name in names:
            if not name or ".ccg" in Path(name).parts:
                continue
            path = top / name
            try:
                stat = path.lstat()
                signature = (stat.st_mode, stat.st_size, stat.st_mtime_ns)
            except OSError:
                signature = None
            result[Path(os.path.relpath(path, workdir)).as_posix()] = (kind, signature)
    return result


class _TaskRun:
    def __init__(self, args, *, task_id=None):
        from ccg_roles import (
            RoleAssignmentConflictError, RoleAssignmentRequiredError, RoleValidationError,
            resolve_execution_binding,
        )

        from ccg_roles import ENGINE_EFFORTS

        self.args = args
        self.workdir = resolve_workdir(args.workdir)
        self.task_id = task_id or args.task_id
        self.safe_id = sanitize_id(self.task_id)
        self.attempt_id = uuid4().hex[:12]
        self.attempt = 1
        self.started = False
        self.before = None
        self.ccg = self.workdir / ".ccg"
        _, self.snapshot = _try_load_state(self.workdir)
        self.info = _harness_info(args, self.workdir)
        defaults = {
            "claude-exec": (DEFAULT_CLAUDE_CLI_MODEL, "high", "env" if _env_str("CCG_CLAUDE_CLI_MODEL") else "builtin"),
            "gemini-exec": (DEFAULT_GEMINI_API_MODEL, None, "env" if _env_str("CCG_GEMINI_API_MODEL") else "builtin"),
            "gemini-review": (DEFAULT_GEMINI_API_REVIEW_MODEL, None,
                              "env" if _env_str("CCG_GEMINI_API_REVIEW_MODEL") else "builtin"),
        }
        if args.command in ("codex-exec", "codex-review"):
            model, source = _codex_model_default()
            effort = "xhigh" if args.command == "codex-exec" else "ultra"
        else:
            model, effort, source = defaults[args.command]
        try:
            role = resolve_execution_binding(
                args.command, self.snapshot, explicit_role=args.role, cli_model=args.model,
                cli_effort=getattr(args, "effort", None), fallback_model=model, fallback_effort=effort,
                fallback_source=source,
            )
        except (RoleAssignmentConflictError, RoleAssignmentRequiredError, RoleValidationError) as exc:
            details = exc.to_dict()
            reason = details.pop("error", "role_assignment_required")
            details.pop("exit_code")
            details.setdefault("role", args.role)
            details.setdefault("requested_model", args.model)
            details.setdefault("requested_effort", getattr(args, "effort", None))
            details.setdefault("model_source", None)
            details.setdefault("assignment_revision", ((self.snapshot or {}).get("role_assignment_meta") or {}).get("revision"))
            raise RunnerError(exc.exit_code, reason, reported_model=None, **details) from None
        args.role_result = {key: value for key, value in role.items() if key not in ("engine", "scope")}
        self.engine = role.pop("engine")
        self.scope = role.pop("scope")
        self.info.update(role, reported_model=None)
        args.model, args.effort = role["requested_model"], role["requested_effort"]
        if args.effort is not None and args.effort not in (ENGINE_EFFORTS[self.engine] or ()):
            raise RunnerError(1, "invalid_model_or_effort", action="CHECK_MODEL_OR_EFFORT")
        self.owner = "codex" if self.engine == "codex-cli" else self.engine

    def scoped_prompt(self, prompt):
        if not self.scope:
            return prompt
        scope = "\n".join(f"- {path}" for path in self.scope)
        return f"{prompt.rstrip()}\n\n## Assigned scope ({self.info['role']})\n{scope}\n"

    def begin(self, *, write=False):
        from ccg_state import generate_workflow_id

        saved = {"saved": False}
        if self.snapshot is not None:
            def mark_running(state):
                state.setdefault("workflow_id", generate_workflow_id())
                task = state.setdefault("subtasks", {}).setdefault(self.task_id, {})
                self.attempt = task.get("attempt", 0) + 1
                task.update(status="running", updated_at=now_iso(), attempt=self.attempt,
                            attempt_id=self.attempt_id, fallback_pending=False)
                task.setdefault("owner", self.owner)
                if self.args.command == "claude-exec" and self.args.claude_policy == "redact":
                    state.update(claude_cli_isolated=False, cn_policy_triggers=[])
                    state.pop("cn_gemini_only", None)

            saved = _update_workflow(self.workdir, self.snapshot, mark_running)
            if saved["saved"] and not self.snapshot.get("workflow_id"):
                self.snapshot = {**self.snapshot, "workflow_id": saved["state"]["workflow_id"]}
        if write and self.scope:
            self.before = _git_status_paths(self.workdir)
        return saved

    def report(self, path, text):
        _, current = _try_load_state(self.workdir)
        if (self.snapshot is not None and current is None
                or (self.snapshot or {}).get("workflow_id") != (current or {}).get("workflow_id")):
            path = path.with_name(f"{path.stem}-{self.attempt_id}{path.suffix}")
        _atomic_write_text(path, text)
        return path

    def finish(self, code, *, status, reason=None, action=None, child=None, text="", report=None,
               session=None, thread=None, cache_session=True, interaction=None, add_dirs=None, sandbox=None,
               quota=None, fallback_model=None, fallback_engine=None, diagnostic=None, promote=None,
               review_alias=None, **fields):
        from ccg_roles import find_out_of_scope_changes
        from ccg_state import generate_workflow_id, legacy_pending_path, pending_dir, record_subtask_and_pending

        decision, notes = _parse_ccg_decisions_and_btw(text) if code in (0, EXIT_NEEDS_USER_DECISION) else (None, [])
        task = {
            "status": status, "effective_engine": fallback_engine or self.engine,
            "effective_model": fallback_model or self.args.model,
            "fallback_pending": code == EXIT_QUOTA_EXHAUSTED,
        }
        if report:
            task["artifact"] = str(report)
        if text.strip():
            task["summary"] = text.strip().splitlines()[0][:160]
        if session and cache_session:
            task["claude_session_id"] = session
        if thread and cache_session:
            task["codex_thread_id"] = thread
        if add_dirs is not None:
            task["add_dirs"] = add_dirs
        if fallback_engine:
            task.update(fallback_from=self.engine, fallback_prompt_file=fields["fallback_prompt_file"])
        if self.before is not None:
            after = _git_status_paths(self.workdir)
            if after is not None:
                changed = sorted(path for path in self.before.keys() | after.keys()
                                 if self.before.get(path) != after.get(path))
                fields["out_of_scope_changes"] = find_out_of_scope_changes(changed, self.scope)
                task["out_of_scope_changes"] = fields["out_of_scope_changes"]

        promoted = False

        def persist(state):
            nonlocal promoted
            if notes:
                _append_notes(self.ccg, f"BTW from `{self.owner}` (`{self.task_id}`)", notes)
            if promote is not None:
                latest, content, primary = promote
                if review_alias is not None:
                    _atomic_write_text(review_alias, content)
                if primary or not latest.exists():
                    _atomic_write_text(latest, content)
                    promoted = True
            if not state:
                raise _NoStateWrite({"saved": False})
            entry = state.setdefault("subtasks", {}).setdefault(self.task_id, {})
            if not decision:
                entry.update(task, updated_at=now_iso())
                entry.setdefault("owner", self.owner)
            if thread and cache_session:
                state.setdefault("codex_sessions", {})[self.task_id] = thread
            if session and cache_session:
                state.setdefault("claude_sessions", {})[self.task_id] = session
                state.setdefault("claude_session_sandboxes", {})[session] = sandbox
                if add_dirs or session in state.get("claude_session_add_dirs", {}):
                    state.setdefault("claude_session_add_dirs", {})[session] = add_dirs or []
            if quota:
                engine = self.engine.partition("-")[0]
                observed = (self.snapshot or {}).get(f"{engine}_quota") or {}
                _apply_quota_result(state, engine, quota, fallback_model, observed, diagnostic)
            if fallback_engine and self.engine == "claude-cli" and not (
                self.info["harness"] == "codex" and sandbox == "read-only"
            ) and state.get("lead_model") != fallback_model:
                state.setdefault("model_switches", []).append({
                    "from": state.get("lead_model"), "to": fallback_model,
                    "reason": reason, "switched_at": now_iso(),
                })
                state["lead_model"] = fallback_model

        if decision:
            if self.snapshot is None or not self.snapshot.get("workflow_id"):
                def identify(state):
                    if not state:
                        state.update(status="in_progress", session_only=True, harness=self.info["harness"])
                    state.setdefault("workflow_id", generate_workflow_id())

                identified = _update_workflow(self.workdir, self.snapshot, identify, allow_missing=True)
                if identified["saved"]:
                    self.snapshot = identified["state"]
            else:
                identified = {"saved": True}
            if identified["saved"]:
                source = "codex-review" if self.args.command == "codex-review" else self.engine
                pending = {
                    **decision, "source": source, "harness": self.info["harness"],
                    "session_id": session if cache_session else None,
                    "thread_id": thread if cache_session else None, "interaction_id": interaction,
                    "report_path": str(report), "btw_notes": notes,
                }
                saved = record_subtask_and_pending(
                    self.workdir, self.task_id, task, pending, exit_code=code, attempt=self.attempt,
                    expect_workflow_id=self.snapshot["workflow_id"],
                )
                if saved["saved"]:
                    decision_id = saved["pending"]["id"]
                    fields.update(decision_id=decision_id, needs_user_decision=True, decision=decision,
                                  decision_file=str(legacy_pending_path(self.workdir)),
                                  pending_decision_file=str(pending_dir(self.workdir) / f"{decision_id}.json"))
                    metadata = _update_workflow(self.workdir, self.snapshot, persist)
                    if not metadata["saved"]:
                        saved = metadata
            else:
                saved = identified
            action = "ASK_USER_VIA_GRILL_ME_AND_RESUME"
            fields.update(needs_user_decision=True, decision=decision)
        else:
            saved = _update_workflow(self.workdir, self.snapshot, persist, allow_missing=True)

        if promote is not None or "updated_latest" in fields:
            fields["updated_latest"] = promoted
        if diagnostic is not None:
            fields["diagnostic"] = diagnostic
        if fallback_engine:
            fields.update(notify_user=True, fallback_pending=True, effective_engine=fallback_engine,
                          effective_model=fallback_model, fallback_engine=fallback_engine, fallback_model=fallback_model)
        return _emit(_result(
            code, child_exit_code=child, started=self.started, resumable=bool((cache_session and (thread or session)) or interaction),
            status=status, reason=reason, action=action, **self.info, **fields,
            **_state_result(saved), task_id=self.task_id, btw_notes=notes,
        ), code)


def _emit_claude_fallback(
    run: _TaskRun,
    workdir: Path,
    ccg_dir: Path,
    task_id: str,
    sandbox: str,
    prompt: str,
    info: dict,
    fallback_tier: int,
    fallback_engine: str,
    fallback_model: str,
    action: str,
    reason: str,
    redact: bool = False,
    diagnostic=None, child=None, session=None, report=None,
    add_dirs=None, cache_session=True,
) -> int:
    """Write the Claude CLI fallback bundle and exit 42."""
    review = info["harness"] == "codex" and sandbox == "read-only"
    if review:
        fallback_engine, fallback_model = _gemini_or_host(workdir, review=True)
        if fallback_engine == "gemini-api":
            action = "FALLBACK_TO_GEMINI_API"
    role = "Reviewer" if review else "Lead Architect"
    safe_id = sanitize_id(task_id)
    fb_path = ccg_dir / "tasks" / f"{safe_id}_claude_fallback_prompt.md"
    expected_report = ccg_dir / "tasks" / f"{safe_id}.md"

    fb_workdir = "." if redact else str(workdir)
    fb_reason = f"{reason}: {diagnostic}" if diagnostic else reason
    fb_expected_report = f".ccg/tasks/{safe_id}.md" if redact else str(expected_report)
    if redact:
        with _locked_vault(workdir) as current:
            fb_reason = current.redact(fb_reason, prepared=True)
            if diagnostic:
                diagnostic = current.redact(diagnostic, prepared=True)

    fb_md = "\n".join(
        [
            f"# {role} Fallback Task Brief (Tier {fallback_tier}): `{task_id}`",
            "",
            f"- **Workdir**: `{fb_workdir}`",
            f"- **Task ID**: `{task_id}`",
            f"- **Fallback Tier**: `{fallback_tier}` (`claude-cli` -> `{fallback_model}`)",
            f"- **Target Model**: `{fallback_model}`",
            f"- **Sandbox Policy**: `{sandbox}`",
            f"- **Fallback Reason**: `{fb_reason}`",
            f"- **Expected Report Path**: `{fb_expected_report}`",
            "",
            "## Instructions for Fallback Reviewer" if review else "## Instructions for Fallback Architect",
            f"1. Respect the sandbox policy (`{sandbox}`: if `read-only`, do NOT modify source files).",
            "2. Execute the exact architectural / engineering task below inside the workdir.",
            f"3. Save a concise Markdown completion summary to `{fb_expected_report}`.",
            "",
            "## Original Task Prompt",
            prompt.strip(),
            "",
        ]
    )
    fb_path = run.report(fb_path, fb_md)
    return run.finish(
        EXIT_QUOTA_EXHAUSTED, status="fallback_pending", reason=reason, action=action,
        quota=reason if reason == "quota_exhausted" else None, diagnostic=diagnostic,
        child=child, session=session, report=report, add_dirs=add_dirs, cache_session=cache_session,
        sandbox=sandbox, fallback_engine=fallback_engine, fallback_model=fallback_model,
        quota_exhausted=reason in ("quota_exhausted", "cooldown_active"), fallback_tier=fallback_tier,
        fallback_prompt_file=str(fb_path), expected_report_path=str(expected_report),
        report_path=str(report) if report else None, session_id=session,
    )

def _saved_claude_add_dirs(state: dict, session_id: str, task_id: str) -> list[str]:
    """Prefer the session, falling back to the task for older checkpoints."""
    saved = (state.get("claude_session_add_dirs") or {}).get(session_id)
    if saved is None:
        task = state.get("subtasks", {}).get(task_id, {})
        if task.get("claude_session_id") != session_id:
            return []
        saved = task.get("add_dirs")
    if not isinstance(saved, list):
        return []
    live = []
    for path in saved:
        try:
            if isinstance(path, str) and path.strip() and Path(path).expanduser().is_dir():
                live.append(path)
        except (OSError, RuntimeError, ValueError):
            # A saved path may be inaccessible or no longer valid on this host.
            continue
    return live


def _resolve_claude_add_dirs(add_dirs: list[str]) -> dict[Path, Path]:
    """Keep the first spelling of each distinct host directory for prompt rewriting."""
    resolved: dict[Path, Path] = {}
    for raw in add_dirs:
        if not raw.strip():
            raise ValueError("--add-dir requires a directory")
        try:
            path = Path(raw).expanduser()
            host = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"--add-dir directory not found: {raw}") from exc
        if not host.is_dir():
            raise ValueError(f"--add-dir is not a directory: {raw}")
        resolved.setdefault(host, path)
    return resolved


def _is_sandbox_mountable_workdir(workdir: Path) -> bool:
    """Exclude broad system roots and sensitive subtrees from workspace mapping."""
    home = Path.home().resolve()
    path = workdir.resolve()
    if not path.is_dir() or path == home or path in home.parents or path == path.parent:
        return False
    exact = {
        Path("/"), Path("/home"), Path("/tmp"), Path("/opt"), Path("/mnt"), Path("/media"),
        home / ".config", home / ".local", home / ".local/libexec", home / ".local/share",
        home / ".gemini", home / ".gemini/config", home / ".gemini/config/plugins",
        home / ".gemini/antigravity",
    }
    if path in exact:
        return False
    prefixes = [
        Path("/etc"), Path("/root"), Path("/proc"), Path("/sys"), Path("/dev"),
        Path("/run"), Path("/boot"), Path("/var"), Path("/usr"), Path("/bin"),
        Path("/sbin"), Path("/lib"), Path("/lib64"),
        home / ".ssh", home / ".gnupg", home / ".aws", home / ".kube", home / ".docker",
        home / ".pki", home / ".claude", home / ".codex", home / ".config/gh",
        home / ".config/gemini-api", home / ".config/gemini-video-review",
        home / ".local/share/claude", home / ".gemini/antigravity-cli",
        *(home / ".gemini/antigravity" / name for name in (
            "brain", "conversations", "conversations_archive", "mcp", "plugin_data",
            "daemon", "presence", "annotations", "persistent_terminals",
        )),
    ]
    config_dir = home / ".config"
    if config_dir in path.parents and "claude" in path.relative_to(config_dir).parts[0].lower():
        return False
    deny_file = _env_str("CCG_CLAUDE_SANDBOX_DENY_FILE")
    if deny_file:
        try:
            for line in Path(deny_file).expanduser().read_text(encoding="utf-8").splitlines():
                prefix = line.strip()
                if prefix and not prefix.startswith("#"):
                    prefixes.append(Path(prefix).expanduser().resolve())
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError(f"Cannot read CCG_CLAUDE_SANDBOX_DENY_FILE: {exc}") from exc
    return not any(path.is_relative_to(prefix) for prefix in prefixes)


def _sanitize_sandbox_mount_alias(name: str, used: set[str]) -> str:
    base = (re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._-") or "dir")[:48]
    alias = base
    index = 2
    while alias in used:
        suffix = f"-{index}"
        alias = base[:48 - len(suffix)] + suffix
        index += 1
    used.add(alias)
    return alias


def _prepare_claude_sandbox(
    config: dict, workdir: Path, add_dirs: dict[Path, Path], readonly: bool,
) -> tuple[dict, dict[str, str]]:
    """Describe the wrapper's expected mounts and build host-to-container replacements."""
    mapped = config["mode"] == "mapped"
    workspace: str | None = str(workdir)
    replacements: dict[str, str] = {}
    if mapped:
        # Check explicit and restored paths before deduplicating against the workspace.
        if any(not _is_sandbox_mountable_workdir(host) for host in add_dirs):
            raise PermissionError("sandbox_add_dir_denied")
        workspace = config["workspace"] if _is_sandbox_mountable_workdir(workdir) else None
        if workspace:
            replacements[str(workdir)] = workspace

    refs: dict[str, str] = {}
    used: set[str] = set()
    for host, raw in add_dirs.items():
        if host == workdir:
            continue
        target = str(host)
        if mapped:
            alias = _sanitize_sandbox_mount_alias(host.name, used)
            target = f"{config['refs_root'].rstrip('/')}/{alias}"
            replacements[str(host)] = target
            if str(raw) not in (".", ".."):
                replacements[str(raw)] = target
        refs[target] = str(host)

    tools = None
    if mapped and config["file_tools"]:
        if not workspace and not refs:
            tools = ""
        elif readonly or not workspace:
            tools = config["readonly_tools"]
        else:
            tools = config["write_tools"]
    return {
        "mode": config["mode"],
        "workspace": workspace,
        "workspace_access": "read-only" if readonly else "read-write",
        "refs": refs,
        "requested_tools": tools,
    }, replacements


def _rewrite_prompt_paths_for_sandbox(prompt: str, replacements: dict[str, str]) -> str:
    """Match longer host paths first and never rewrite a replacement a second time."""
    paths = sorted((p for p in replacements if p != "/"), key=len, reverse=True)
    if not paths:
        return prompt
    pattern = r"(?<![A-Za-z0-9._/\\-])(?:" + "|".join(map(re.escape, paths)) + r")(?![A-Za-z0-9._-])"
    return re.sub(pattern, lambda match: replacements[match.group()], prompt)


def _claude_sandbox_note(sandbox: dict) -> str:
    lines = ["## Filesystem (sandbox wrapper)"]
    workspace = sandbox["workspace"]
    if workspace:
        lines.append(f"- Primary workspace ({sandbox['workspace_access']}) at `{workspace}`")
    else:
        lines.append("- The primary workspace is not mounted.")
    for target in sandbox["refs"]:
        lines.append(f"- Read-only reference directory at `{target}`")
    tools = sandbox["requested_tools"]
    if tools is None:
        return "\n".join(lines)
    lines.append(f"- Active built-in tools are `{tools or '(none)'}`. Shell and Bash are unavailable.")
    if tools:
        lines.append("- Use the available file tools directly for audits and report repo-relative paths.")
        if workspace and sandbox["workspace_access"] == "read-write":
            lines.append(f"- Limit edits and writes to `{workspace}`.")
    return "\n".join(lines)


# Prompt-only redaction. The vault is local to a workspace and never injected.
_BRIEF_ACTION = "UPDATE_ENGLISH_BRIEF_AND_RETRY"
_STATE_ACTION = "REVIEW_REDACTION_STATE"
_DOC4 = tuple(ipaddress.ip_network(s) for s in ("198.51.100.0/24", "203.0.113.0/24", "192.0.2.0/24"))
_PRIVATE4 = tuple(ipaddress.ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))
_ULA = ipaddress.ip_network("fc00::/7")
_LINK = ipaddress.ip_network("fe80::/10")
_DOC6 = ipaddress.ip_network("2001:db8::/32")
_PRIVATE_POOL = ipaddress.ip_network("10.254.0.0/16")
_V6_POOLS = tuple(ipaddress.ip_network(s) for s in (
    "2001:db8:cc00::/112", "fdcc:cc00::/112", "fe80::cc00:0/112",
))
_STANDIN_RANGES = [str(net) for net in (*_DOC4, _PRIVATE_POOL, *_V6_POOLS)] + ["ccgv-h*.example.net"]
_STANDARD_NETWORKS = {*_DOC4, *_PRIVATE4, _PRIVATE_POOL, _ULA, _LINK, *_V6_POOLS,
                      ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("169.254.0.0/16")}
_MASKS = {ipaddress.IPv4Network((0, n)).netmask for n in range(33)}
_MASKS.update(ipaddress.IPv6Network((0, n)).netmask for n in range(129))
_EXEMPT_IPS = {ipaddress.ip_network(s) for s in (
    "127.0.0.0/8", "0.0.0.0/32", "169.254.169.254/32", "::/128", "::1/128", *_DOC4, _DOC6,
)}

_V4 = r"(?:[0-9]{1,3}\\?\.){3}[0-9]{1,3}"
_V4_BOUND = rf"(?<![a-zA-Z0-9.])(?<!\\\.)(?:{_V4})(?![a-zA-Z0-9]|\\?\.[0-9])"
_V6 = rf"(?:[0-9a-fA-F]{{0,4}}:){{2,8}}(?:{_V4}|[0-9a-fA-F]{{0,4}})(?:%[a-zA-Z0-9_.-]+)?"
_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_DOMAIN = rf"(?:{_LABEL}\.)+(?:[a-zA-Z]{{2,63}}|xn--[a-zA-Z0-9-]{{2,59}})"
_HOST_ALIAS = re.compile(r"(?:^|\.)(ccgv-h[0-9]{3,}\.example\.net)$", re.I)
_OPAQUE = r"CCGV_[A-Z]+_[0-9]{3,}"
_TOKEN = re.compile(
    rf"(?P<opaque>{_OPAQUE})"
    rf"|(?P<ip>{_V4_BOUND}|(?<![a-zA-Z0-9]){_V6})(?:/(?P<bits>[0-9]{{1,3}}))?(?![a-zA-Z0-9])"
    rf"|(?<![a-zA-Z0-9-])(?P<domain>{_DOMAIN})(?![a-zA-Z0-9-])"
)
_CJK = re.compile(r"[\u1100-\u11ff\u2e80-\u31ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f\U00020000-\U000323af]")
_CODE = re.compile(r"(?<!\x60)(\x60+)(?!\x60)(.*?)(?<!\x60)\1(?!\x60)|^~~~[^\n]*\n(.*?)^~~~[ \t]*$", re.M | re.S)
_PEM_NL = r"(?:\r?\n|(?:\\r)?\\n)"
_PEM = re.compile(
    r"-----BEGIN (?:[A-Z0-9-]+ )*PRIVATE KEY-----"
    rf"(?:(?:[ \t]*{_PEM_NL}[ \t]*(?:Proc-Type|DEK-Info):[^\r\n\\]+)+[ \t]*{_PEM_NL})?"
    rf"(?P<body>(?:[ \t]*{_PEM_NL}[ \t]*(?:[A-Za-z0-9+/]+={{0,2}}|={{1,2}}))+|[A-Za-z0-9+/]+={{0,2}})"
    rf"(?P<end>[ \t]*{_PEM_NL}[ \t]*-----END (?:[A-Z0-9-]+ )*PRIVATE KEY-----|[ \t]*-----END (?:[A-Z0-9-]+ )*PRIVATE KEY-----)?"
)
_PEM_LAST_LINE = re.compile(rf"[ \t]*{_PEM_NL}[ \t]*(?:[A-Za-z0-9+/]+={{0,2}}|={{1,2}})\Z")
_CRED_KEY = (
    r"(?:[A-Za-z0-9_-]*(?:api[_-]?key|access[_-]?key|secret(?:[_-]?key)?|token|pass(?:word|wd)|private[_-]?key)"
    r"|(?:[A-Za-z0-9_-]+[_-])?(?:pass|pwd))"
)
_CREDENTIAL = re.compile(
    r"(?P<api>(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AIza|AKIA)[a-zA-Z0-9_-]{12,}"
    r"|eyJ[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+)"
    r"|(?i:(?<![A-Za-z0-9+._-])[a-z][a-z0-9+.-]*://)(?P<auth>[^\s/?#:@]*:[^\s/?#@]+)@"
    r"|(?i:(?<![A-Za-z0-9_-])(?:ssh|sftp|scp|rsync)[ \t]+)(?P<login>[^\s:@/]+:[^\s@/]+)@"
    r"|(?P<auth_hdr>(?i:(?<![A-Za-z0-9_-])authorization[ \t]*:[ \t]*))?(?P<scheme>(?i:(?<![A-Za-z0-9_-])(?:bearer|basic)))[ \t]+(?P<bearer>[a-zA-Z0-9._~+/=-]{8,})"
    rf"""|(?i:(?<![A-Za-z0-9_-]){_CRED_KEY}(?:\\?['"])?[ \t]*[:=][ \t]*)"""
    r"""(?:\\"(?P<esc_double>(?:[^"\\\n]|\\[^"\n])+)\\"|"(?P<double>[^"\n]+)"|'(?P<single>[^'\n]+)'|(?P<plain>[^\s'"\x60,;&<>}\]\u3000-\u303f\uff00-\uffef\u4e00-\u9fff]+))"""
)
_CRED_PLACEHOLDERS = frozenset({
    "true", "false", "null", "none", "undefined", "required", "optional",
    "disabled", "enabled", "example", "dummy", "test", "placeholder", "changeme",
})
_CRED_CODE_CALL = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_.]*\([^)]*\)?$")
_USER_EXEMPT = frozenset({
    "string", "str", "int", "integer", "float", "number", "bool", "boolean",
    "object", "any", "unknown", "void", "null", "none", "undefined",
    "optional", "required", "true", "false", "dict", "list", "array", "map",
    "set", "tuple", "bytes", "text", "char", "varchar", "uuid", "email",
    "type", "class", "struct", "interface", "model", "schema", "record", "entity",
    "user", "username", "login", "root", "admin", "administrator",
    "guest", "anonymous", "default", "example", "dummy", "placeholder",
})
_CLAUDE_ENV_KEEP = frozenset({
    "PATH", "HOME", "USER", "USERNAME", "LOGNAME", "SHELL",
    "TMPDIR", "TEMP", "TMP",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
    "LANG", "LC_ALL", "LC_CTYPE", "TERM",
    "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
    "CLAUDE_CONFIG_DIR", "CCG_HARNESS", "CCG_CLAUDE_BIN",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "CLAUDE_STREAM_IDLE_TIMEOUT_MS", "CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS",
    "CLAUDE_STREAM_FIRST_BYTE_TIMEOUT_MS", "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK",
})
_CLAUDE_ENV_STRIP = frozenset({"CCG_VAULT_FILE", "CCG_REDACTION_STATE_DIR"})


def _pem_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for match in _PEM.finditer(text):
        start, end = match.span()
        body = match["body"]
        if (not match["end"] and end < len(text) and text[end] in (" ", "\t")
                and re.match(r"[ \t]+[^\r\n \t]", text[end:])):
            tail = _PEM_LAST_LINE.search(body)
            if tail and tail.start() > 0:
                body = body[:tail.start()]
                end = match.start("body") + tail.start()
        b64 = re.sub(rf"{_PEM_NL}|[ \t]+", "", body)
        if len(b64) >= 64:
            spans.append((start, end))
    return spans


def _is_outer_closing_quote(text: str, match, group: str) -> bool:
    if group == "esc_double":
        q_pos = match.start(group) - 2
        if q_pos < 0 or text[q_pos:q_pos + 2] != r'\"':
            return False
        prefix = text[match.start():q_pos]
        if r'\"' in prefix:
            return False
        return match.start() >= 2 and text[match.start() - 2:match.start()] == r'\"'
    q = '"' if group == "double" else "'"
    q_pos = match.start(group) - 1
    if q_pos < 0 or text[q_pos] != q:
        return False
    prefix = text[match.start():q_pos]
    if q in prefix:
        return False
    if match.start() > 0 and text[match.start() - 1] == q:
        return True
    if q == '"':
        line_start = text.rfind("\n", 0, match.start()) + 1
        before = text[line_start:q_pos]
        if len(re.findall(r'(?<!\\)(?:\\\\)*"', before)) % 2 == 1:
            return True
    return False


def _is_placeholder_secret(value: str) -> bool:
    low = value.lower()
    return (low in _CRED_PLACEHOLDERS
            or (value.startswith("<") and value.endswith(">"))
            or bool(re.fullmatch(r"x{4,}", low)))


def _credential_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for match in _CREDENTIAL.finditer(text):
        group = match.lastgroup
        start, end = match.span(group)
        value = match[group]
        if group in ("plain", "bearer"):
            while value.endswith("."):
                value = value[:-1]
                end -= 1
            if group == "plain" and value.endswith(")") and "(" not in value:
                value = value[:-1]
                end -= 1
        if not value or re.fullmatch(_OPAQUE, value) or value.startswith(("$", "{")):
            continue
        if group == "bearer":
            if len(value) < 8 or _is_placeholder_secret(value):
                continue
            if not match["auth_hdr"]:
                scheme = (match["scheme"] or "").lower()
                if scheme == "basic":
                    if not (re.fullmatch(r"[A-Za-z0-9+/]+=*", value) and re.search(r"[0-9+/=]", value)):
                        continue
                elif not re.search(r"[0-9._~+/=-]", value):
                    continue
        elif group in ("esc_double", "double", "single", "plain"):
            if group in ("esc_double", "double", "single") and _is_outer_closing_quote(text, match, group):
                continue
            if len(value) < 8 or _is_placeholder_secret(value):
                continue
            if group == "plain" and (
                value.startswith(("os.", "process.env.", "getenv(", "self."))
                or bool(_CRED_CODE_CALL.fullmatch(value))
            ):
                continue
        spans.append((start, end))
    return spans


def _has_secret(value: str) -> bool:
    return bool(_pem_spans(value) or _credential_spans(value))
_PERSONAL = re.compile(
    rf"(?<![a-zA-Z0-9])(?P<EMAIL>[a-zA-Z0-9_%+~-][a-zA-Z0-9._%+~-]{{0,63}}@{_DOMAIN})(?![a-zA-Z0-9])"
    r"|(?<![a-zA-Z0-9])(?P<ID>[0-9]{17}[0-9Xx]|[0-9]{15}|[0-9]{3}-[0-9]{2}-[0-9]{4})(?![a-zA-Z0-9])"
    r"|(?<![a-zA-Z0-9])(?P<PHONE>(?:\+?86[ -]?)?1[3-9][0-9]{9}|(?:\+?1[ -]?)?\(?[0-9]{3}\)?[ -][0-9]{3}[ -][0-9]{4})(?![a-zA-Z0-9])"
    r"|(?<![A-Za-z0-9_.-])(?P<HOME>/(?:home|Users)/[a-zA-Z0-9._-]+|[A-Za-z]:[\\/]+Users[\\/]+[a-zA-Z0-9._-]+)"
    r"|(?<![A-Za-z0-9_-])(?i:(?:user(?:name)?|login))(?P<user_sep>[ \t]*[:=][ \t]*)(?P<user_q>['\"]?)(?P<USER>[a-zA-Z0-9._-]+)(?![a-zA-Z0-9._@-])"
)


class RedactionError(Exception):
    def __init__(self, reason: str, action: str = _BRIEF_ACTION, **details):
        super().__init__(reason)
        self.reason, self.action, self.details = reason, action, details


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _vault_path(workdir: Path) -> Path:
    if os.name == "nt":
        base = _env_path("LOCALAPPDATA", Path.home() / "AppData" / "Local")
    else:
        base = _env_path("XDG_STATE_HOME", Path.home() / ".local" / "state")
    folder = _env_path("CCG_REDACTION_STATE_DIR", base / "ccg-workflow" / "redaction")
    path = folder / (_digest(os.path.normcase(str(workdir))) + ".json")
    if _env_str("CCG_VAULT_FILE"):
        path = Path(_env_str("CCG_VAULT_FILE")).expanduser().absolute()
    return path.parent.resolve() / path.name


@contextmanager
def _locked_vault(workdir: Path):
    path = _vault_path(workdir)
    lock = path.with_name(path.name + ".lock")
    try:
        if (workdir in path.parents or path.is_symlink() or lock.is_symlink()
                or (path.exists() and not path.is_file())):
            raise RedactionError("unsafe_vault_path", _STATE_ACTION)
        created = not path.parent.exists()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        dedicated = not _env_str("CCG_VAULT_FILE") and (
            path.parent.name == "redaction" or not any(path.parent.iterdir())
        )
        if os.name != "nt" and (created or dedicated):
            path.parent.chmod(0o700)
        with lock.open("a+b") as handle:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                if path.exists():
                    data = json.loads(path.read_text(encoding="utf-8"))
                else:
                    data = {"version": 1, "generation": 1, "entries": [], "sessions": {}}
                vault = _Vault(data)
                if os.name != "nt" and path.exists():
                    path.chmod(0o600)
                generation = vault.generation
                try:
                    yield vault
                except RedactionError:
                    if vault.generation != generation:
                        atomic_write_json(path, data)
                    raise
                atomic_write_json(path, data)
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)
    except (ValueError, OSError, TypeError, KeyError, RuntimeError, IndexError) as exc:
        raise RedactionError("redaction_state_error", _STATE_ACTION) from exc


def _address(match):
    raw = match["ip"].replace("\\.", ".").partition("%")[0]
    try:
        ip = ipaddress.ip_address(raw)
        if match["bits"] is not None and int(match["bits"]) != ip.max_prefixlen:
            return ipaddress.ip_network(f"{ip}/{match['bits']}", strict=False)
        return ip
    except ValueError:
        return None


def _in_pool(ip):
    return any(ip in pool for pool in (*_DOC4, _PRIVATE_POOL, *_V6_POOLS))


def _counter(text: str) -> Counter:
    found = Counter()
    for match in _TOKEN.finditer(text):
        if match["opaque"]:
            found[match[0]] += 1
        elif match["domain"]:
            if _HOST_ALIAS.search(match[0]):
                found[match[0].lower()] += 1
        else:
            addr = _address(match)
            if addr is not None and _in_pool(getattr(addr, "network_address", addr)):
                found[match[0]] += 1
    return found


def _remote_domains(text: str, hits: list[str]) -> set[str]:
    targets = set()
    for hit in hits:
        targets.update(re.findall(_DOMAIN, hit.split()[-1].lower()))
    for match in re.finditer(
        rf"(?i)(?:(?<![A-Za-z0-9+._-])[a-z][a-z0-9+.-]*://(?:[^\s/@]+@)?|(?<![A-Za-z0-9_-])(?:host|domain)[ \t]*[:=][ \t]*['\"]?)({_DOMAIN})",
        text,
    ):
        targets.add(match[1].lower())
    return targets


def _quoted_literals(text: str) -> list[str]:
    literals = []

    def remove_code(match):
        literal = match[2] or match[3] or ""
        if _CJK.search(literal):
            literals.append(literal)
        return ""

    if _CJK.search(_CODE.sub(remove_code, text)):
        raise RedactionError("cjk_in_english_body")
    return literals


class _Vault:
    def __init__(self, data):
        if (not isinstance(data, dict) or data.get("version") != 1
                or type(data.get("generation")) is not int or data["generation"] < 1
                or not isinstance(data.get("entries"), list) or not isinstance(data.get("sessions"), dict)
                or not isinstance(data.get("prepared_inputs", {}), dict)
                or any(type(g) is not int or not 1 <= g <= data["generation"] for g in data["sessions"].values())):
            raise RedactionError("invalid_vault", _STATE_ACTION)
        self.data = data
        self.forward = {}
        self.reverse = {}
        self.used = set()
        self.reserved = set()
        self.networks = []
        self.domains = set()
        self.counts = Counter()
        self.sensitive = set()
        self.unresolved = set()
        self.next_number = Counter()
        self.ip_candidates = {}
        for entry in data["entries"]:
            if not isinstance(entry, dict) or type(entry.get("active")) is not bool:
                raise RedactionError("invalid_vault_entry", _STATE_ACTION)
            kind, real, alias = entry["kind"], entry["real"], entry["standin"]
            if (not all(isinstance(value, str) and value for value in (kind, real, alias))
                    or alias in self.used or not _TOKEN.fullmatch(alias)
                    or (kind == "IP" and not _in_pool(ipaddress.ip_address(alias)))
                    or (kind in ("HOST", "DOMAIN") and not _HOST_ALIAS.fullmatch(alias))
                    or (kind not in ("IP", "HOST", "DOMAIN") and not alias.startswith(f"CCGV_{kind}_"))
                    or (kind == "SECRET" and not re.fullmatch("[a-f0-9]{64}", real))):
                raise RedactionError("invalid_vault_entry", _STATE_ACTION)
            if kind == "IP":
                ipaddress.ip_address(real)
            if kind in ("HOST", "DOMAIN"):
                if not re.fullmatch(_DOMAIN, real):
                    raise RedactionError("invalid_vault_entry", _STATE_ACTION)
                real = entry["real"] = real.lower()
                self.domains.add(real)
            self.used.add(alias)
            if entry["active"]:
                if (kind, real) in self.forward:
                    raise RedactionError("duplicate_vault_entry", _STATE_ACTION)
                self.forward[kind, real] = alias
                self.reverse[alias] = entry

    @property
    def generation(self):
        return self.data["generation"]

    def reserve(self, text, prepared=False):
        for match in _TOKEN.finditer(text):
            if match["ip"]:
                addr = _address(match)
                if addr is None:
                    continue
                if hasattr(addr, "network_address"):
                    if addr not in _STANDARD_NETWORKS and _in_pool(addr.network_address):
                        self.networks.append(addr)
                    continue
                if not _in_pool(addr):
                    continue
                value = str(addr)
            elif match["domain"]:
                alias = _HOST_ALIAS.search(match[0])
                if not alias:
                    continue
                value = alias[1].lower()
            else:
                value = match[0]
            if not (prepared and value in self.reverse):
                self.reserved.add(value)

    def _occupied(self, addr):
        return str(addr) in self.reserved or any(addr in net for net in self.networks)

    def finish_reservations(self):
        changed = False
        # Keep a complete private /24 together when a later literal occupies one of its addresses.
        blocked = {v.rsplit(".", 1)[0] for v in self.reserved if v.startswith("10.254.")}
        for net in self.networks:
            if net.version == 4 and net.overlaps(_PRIVATE_POOL):
                blocked.update(str(n[0]).rsplit(".", 1)[0] for n in _PRIVATE_POOL.subnets(new_prefix=24)
                               if n.overlaps(net))
        for alias, entry in list(self.reverse.items()):
            if (alias in self.reserved or alias.rsplit(".", 1)[0] in blocked
                    or (entry["kind"] == "IP" and self._occupied(ipaddress.ip_address(alias)))):
                entry["active"] = False
                del self.forward[entry["kind"], entry["real"]]
                del self.reverse[alias]
                changed = True
        if changed:
            self.data["generation"] += 1

    def _allocate_ip(self, real):
        addr = ipaddress.ip_address(real)
        if addr.version == 4 and any(addr in net for net in _PRIVATE4):
            source = real.rsplit(".", 1)[0]
            prefixes = {value.rsplit(".", 1)[0]: alias.rsplit(".", 1)[0]
                        for (kind, value), alias in self.forward.items()
                        if kind == "IP" and alias.startswith("10.254.")}
            if source in prefixes:
                candidates = [ipaddress.ip_address(prefixes[source] + "." + real.split(".")[-1])]
            else:
                taken = {v.rsplit(".", 1)[0] for v in self.used | self.reserved if v.startswith("10.254.")}
                candidates = (net[int(addr) % 256] for net in _PRIVATE_POOL.subnets(new_prefix=24)
                              if str(net[0]).rsplit(".", 1)[0] not in taken
                              and not any(n.version == 4 and n.overlaps(net) for n in self.networks))
        else:
            if addr.version == 4:
                pool = _DOC4
                indices = range(101, 255)
            else:
                pool = (_V6_POOLS[1 if addr in _ULA else 2 if addr in _LINK else 0],)
                indices = range(1, 65536)
            if pool not in self.ip_candidates:
                self.ip_candidates[pool] = (net[n] for net in pool for n in indices)
            candidates = self.ip_candidates[pool]
        for candidate in candidates:
            if str(candidate) not in self.used and not self._occupied(candidate):
                return str(candidate)
        raise RedactionError("standin_pool_exhausted", "REVIEW_REDACTION_STATE")

    def _alias(self, kind, value, validate):
        if kind != "SECRET" and _has_secret(value):
            kind = "SECRET"
        if validate:
            raise RedactionError("sensitive_english_text")
        self.sensitive.add(value)
        self.counts[kind] += 1
        real = _digest(value) if kind == "SECRET" else value
        if (kind, real) in self.forward:
            return self.forward[kind, real]
        if kind == "IP":
            alias = self._allocate_ip(real)
        else:
            while True:
                self.next_number[kind] += 1
                number = self.next_number[kind]
                alias = (f"ccgv-h{number:03d}.example.net" if kind in ("HOST", "DOMAIN")
                         else f"CCGV_{kind}_{number:03d}")
                if alias not in self.used and alias not in self.reserved:
                    break
        entry = {"kind": kind, "real": real, "standin": alias, "active": True}
        self.data["entries"].append(entry)
        self.forward[kind, real] = alias
        self.reverse[alias] = entry
        self.used.add(alias)
        return alias

    def _ip(self, match, validate, prepared):
        addr = _address(match)
        if addr is None:
            return match[0]
        if hasattr(addr, "network_address"):
            if addr in _STANDARD_NETWORKS or any(addr.version == n.version and addr.subnet_of(n) for n in _EXEMPT_IPS):
                return match[0]
            return self._alias("NET", match[0], validate)
        if (addr in _MASKS or any(addr in net for net in _EXEMPT_IPS)
                or (prepared and str(addr) in self.reverse)):
            return match[0]
        alias = self._alias("IP", str(addr), validate)
        return _format_address(alias, match)

    def redact(self, text, *, validate=False, prepared=False):
        """Find spans in the original only. Never feed replacements back to the matcher."""
        hits = _detect_remote_shell_commands(text)
        detected = _remote_domains(text, hits)
        if validate:
            domains = self.domains | detected
        else:
            self.domains.update(detected)
            domains = self.domains
        remote_logins = {hit.split()[-1].lower() for hit in hits if "@" in hit}
        spans = []
        for start, end in _pem_spans(text):
            spans.append((start, end, "SECRET", None))
        for start, end in _credential_spans(text):
            spans.append((start, end, "SECRET", None))
        for match in _PERSONAL.finditer(text):
            kind = match.lastgroup
            value = match[kind]
            if re.fullmatch(_OPAQUE, value.partition("@")[0]):
                continue
            start, end = match.span(kind)
            if kind == "USER":
                if value.lower() in _USER_EXEMPT:
                    continue
                if (":" in (match["user_sep"] or "") and not match["user_q"]
                        and re.match(r"[ \t]+[A-Za-z]+(?![A-Za-z]|[ \t]*[:=])", text[end:])):
                    continue
            if kind == "EMAIL" and value.lower() in remote_logins:
                end, kind = start + value.index("@"), "USER"
            spans.append((start, end, kind, None))
        for match in re.finditer(r"(?<![a-zA-Z0-9_.-])([a-zA-Z0-9_.-]+)@(?=\[?[0-9a-fA-F:.]+(?:%[a-zA-Z0-9_.-]+)?\]?(?![a-zA-Z0-9_.-]))", text):
            if not re.fullmatch(_OPAQUE, match[1]):
                spans.append((*match.span(1), "USER", None))
        home = str(Path.home())
        if len(home) > 3:
            for match in re.finditer(re.escape(home) + r"(?![a-zA-Z0-9_.-])", text):
                spans.append((*match.span(), "HOME", None))
        seen_logins = set()
        for login_key in ("USERNAME", "USER", "LOGNAME"):
            login = _env_str(login_key)
            if login and login.lower() not in ("user", "root", "admin", "administrator") and login not in seen_logins:
                seen_logins.add(login)
                for match in re.finditer(r"(?<![a-zA-Z0-9_.-])" + re.escape(login) + r"(?![a-zA-Z0-9_.-])", text):
                    spans.append((*match.span(), "USER", None))
        for match in _TOKEN.finditer(text):
            if match["ip"]:
                spans.append((*match.span(), "IP", match))
            elif match["domain"] and not _HOST_ALIAS.search(match[0]):
                domain = match[0].lower()
                for i in [0] + [m.end() for m in re.finditer(r"\.", domain)]:
                    target = domain[i:]
                    if target in domains:
                        kind = "DOMAIN" if ("DOMAIN", target) in self.forward else "HOST"
                        spans.append((match.start()+i, match.end(), kind, None))
                        break
        selected = []
        for span in sorted(spans, key=lambda row: (row[0], -row[1], 0 if row[2] == "SECRET" else 1)):
            start, end, kind, match = span
            if selected and start < selected[-1][1]:
                if kind == "SECRET" and selected[-1][2] != "SECRET":
                    while selected and start < selected[-1][1] and selected[-1][2] != "SECRET":
                        selected.pop()
                    if selected and start < selected[-1][1]:
                        continue
                else:
                    continue
            selected.append(span)
        pieces, pos = [], 0
        for start, end, kind, match in selected:
            value = text[start:end]
            if kind == "IP":
                alias = self._ip(match, validate, prepared)
            else:
                alias = self._alias(kind, value.lower() if kind in ("HOST", "DOMAIN") else value, validate)
            pieces.extend((text[pos:start], alias))
            pos = end
        pieces.append(text[pos:])
        return "".join(pieces)

    def restore(self, text):
        def replace(match):
            value = match[0]
            prefix = ""
            if match["ip"]:
                addr = _address(match)
                if addr is None or hasattr(addr, "network_address"):
                    return value
                key = str(addr)
            elif match["domain"]:
                host = _HOST_ALIAS.search(value)
                if not host:
                    return value
                prefix, key = value[:host.start(1)], host[1].lower()
            else:
                key = value
            entry = self.reverse.get(key)
            if entry is None:
                if not match["ip"] and key not in self.reserved:
                    self.unresolved.add(key)
                return value
            if entry["kind"] == "SECRET":
                return value
            if match["ip"]:
                return _format_address(entry["real"], match)
            return prefix + entry["real"]

        return _TOKEN.sub(replace, text)

    def report(self):
        return {"scope": "prompt", "workspace_files": "unprotected",
                "replacements": sum(self.counts.values()), "counts": dict(self.counts),
                "unresolved": sorted(self.unresolved), "standin_ranges": _STANDIN_RANGES,
                "generation": self.generation}


def _format_address(value, match):
    if "\\." in match["ip"]:
        value = value.replace(".", "\\.")
    _, sep, zone = match["ip"].partition("%")
    return value + sep + zone + ("/" + match["bits"] if match["bits"] else "")


def _prepared_file(path, workdir):
    ccg = workdir / ".ccg"
    if ccg not in path.parents:
        return False
    relative = path.relative_to(ccg)
    return (".en." in path.name or relative.parts == ("plan.md",) or relative.parts[0] == "reviews"
            or (relative.parts[0] == "tasks" and not path.name.endswith(("_answers.json", "btw_note.txt"))))


def _reserve_files(vault, workdir, refs):
    """Read only for collision detection. Never change or present these files as redacted."""
    inputs = vault.data.get("prepared_inputs", {})
    for root in dict.fromkeys([workdir, *refs]):
        for parent, dirs, files in os.walk(root):
            dirs[:] = [name for name in dirs if name not in (".git", "__pycache__", "node_modules", ".venv")]
            for name in files:
                path = Path(parent) / name
                if path.is_symlink() or not path.is_file():
                    continue
                prepared = _prepared_file(path, workdir)
                if inputs and not prepared:
                    expected = inputs.get(_digest(os.path.normcase(str(path))))
                    if expected:
                        prepared = hashlib.sha256(path.read_bytes()).hexdigest() == expected
                with path.open("rb") as stream:
                    for line in stream:
                        if b"\0" in line:
                            break
                        lower = line.lower()
                        if any(hint in lower for hint in (b"ccgv", b"198.", b"203.", b"192.", b"10.",
                                                          b"\\.", b":cc00", b"/")):
                            vault.reserve(line.decode("utf-8", "ignore"), prepared=prepared)


_EN_MARKER = re.compile(r"^<!-- ccg-en: (.+?) -->[ \t]*$", re.M)


def _read_brief(path):
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    markers = list(_EN_MARKER.finditer(text))
    if not markers or text[:markers[0].start()].strip():
        return {}
    records = {}
    for i, marker in enumerate(markers):
        try:
            meta = json.loads(marker[1])
            key, source_hash = meta["id"], meta["source_hash"]
            if not isinstance(key, str) or key in records or not isinstance(source_hash, str):
                return {}
        except (ValueError, KeyError, TypeError):
            return {}
        end = markers[i+1].start() if i+1 < len(markers) else len(text)
        records[key] = (source_hash, text[marker.end():end].strip())
    return records


def _brief_sources(ccg_dir, task_id=None, prompt_file=None, *, executing=False):
    sources = [ccg_dir / "goal.md", ccg_dir / "decisions.md"]
    for folder in (ccg_dir, ccg_dir / "decisions", ccg_dir / "tasks"):
        for path in sorted(folder.glob("resume_*_prompt.txt")):
            if executing:
                if prompt_file not in (path, path.with_suffix(".en.txt")):
                    continue
            elif task_id:
                key = path.stem[len("resume_"):-len("_prompt")]
                resolved = ccg_dir / "decisions" / f"resolved_{key}.json"
                if key != task_id and resolved.exists():
                    if json.loads(resolved.read_text(encoding="utf-8")).get("task_id") != task_id:
                        continue
                elif key != task_id:
                    continue
            sources.append(path)
    result = {}
    for path in sources:
        if not path.exists():
            continue
        if path.is_symlink():
            raise RedactionError("unsafe_brief_path", _STATE_ACTION)
        target = path.with_suffix(".en" + path.suffix)
        if target.is_symlink():
            raise RedactionError("unsafe_brief_path", _STATE_ACTION)
        kind = "resume" if path.suffix == ".txt" else path.stem
        source = path.read_text(encoding="utf-8").strip()
        parts = re.split(r"(?m)(?=^##[ \t]+)", source) if kind == "decisions" else [source]
        parts = [part.strip() for part in parts if part.strip()] or [""]
        stem = path.relative_to(ccg_dir).with_suffix("").as_posix()
        if kind != "decisions":
            result[target] = [(f"{stem}:1", kind, parts[0])]
            continue
        headings = [part.partition("\n")[0] for part in parts]
        counts = Counter(headings)
        occurrences = Counter()
        result[target] = []
        for heading, part in zip(headings, parts):
            key = f"decision-{_digest(heading)[:16]}"
            if counts[heading] > 1:
                key += f"-{_digest(part)[:12]}"
                occurrences[key] += 1
                if occurrences[key] > 1:
                    key += f"-{occurrences[key]}"
            result[target].append((key, kind, part))
    return result


def _validate_translation(vault, entry, text):
    if not isinstance(text, str) or not text.strip() or "<!-- ccg-en:" in text:
        raise RedactionError("invalid_english_entry")
    if _counter(text) != entry["expected_standins"]:
        raise RedactionError("standin_mismatch")
    def domains(value):
        return {m[0].lower() for m in _TOKEN.finditer(value) if m["domain"]}

    if domains(text) - domains(entry["redacted_text"]):
        raise RedactionError("unexpected_english_domain")
    vault.redact(text, validate=True, prepared=True)
    return _quoted_literals(text)


def _translations(args):
    try:
        inputs = {}
        if args.input_file:
            path = args.input_file.resolve()
            raw = path.read_bytes()
            # A saved translation request contains current aliases. Only trust those exact bytes.
            inputs[_digest(os.path.normcase(str(path)))] = hashlib.sha256(raw).hexdigest()
            payload = json.loads(raw.decode("utf-8-sig"))
        else:
            payload = json.loads(args.input_json)
        if isinstance(payload, dict):
            payload = payload.get("entries", payload.get("translations", payload.get("items")))
        if not isinstance(payload, list):
            raise ValueError
        result = {}
        for item in payload:
            key = item["id"]
            if not isinstance(key, str) or key in result:
                raise ValueError
            text = next((item[k] for k in ("english_text", "text", "translation", "english", "text_en") if k in item), None)
            result[key] = (item["source_hash"], text)
        return result, inputs
    except (KeyError, OSError, ValueError, TypeError) as exc:
        raise RedactionError("invalid_english_input") from exc


def _english_briefs(vault, sources, operation, updates=None):
    """Re-derive entries from local sources. Never trust a caller's hashes or stand-in list."""
    pending, quoted, pruned, briefs, writes = [], [], [], {}, {}
    for parts in sources.values():
        for _, _, original in parts:
            vault.domains.update(_remote_domains(original, _detect_remote_shell_commands(original)))
    for target, parts in sources.items():
        existing = _read_brief(target)
        keys = {key for key, _, _ in parts}
        stale = sorted(set(existing) - keys)
        by_hash = {record[0]: record for key, record in existing.items()
                   if key in stale and (key.startswith("decision-") or re.fullmatch(r"decisions:\d+", key))}
        source_hashes = {key: _digest(original) for key, _, original in parts}
        if operation == "execute" and (
            any(existing[key][0] not in source_hashes.values() for key in stale)
            or any(key not in existing and digest not in by_hash for key, digest in source_hashes.items())
        ):
            raise RedactionError("missing_or_stale_english_brief")
        records, bodies = [], []
        for key, kind, original in parts:
            text = vault.redact(original)
            source_hash = source_hashes[key]
            entry = {"id": key, "kind": kind, "source_hash": source_hash,
                     "redacted_text": text, "expected_standins": _counter(text)}
            saved = existing.get(key)
            if saved is None and kind == "decisions":
                saved = by_hash.get(source_hash)
            if updates is not None:
                if key in updates:
                    saved = updates.pop(key)
                elif kind == "decisions":
                    legacy_key = next((old for old, record in updates.items()
                                       if re.fullmatch(r"decisions:\d+", old) and record[0] == source_hash), None)
                    if legacy_key is not None:
                        saved = updates.pop(legacy_key)
            try:
                if not saved or saved[0] != entry["source_hash"]:
                    raise RedactionError("stale_source_hash")
                quoted.extend(_validate_translation(vault, entry, saved[1]))
            except RedactionError:
                if operation != "prepare":
                    raise
                pending.append(entry)
                continue
            meta = json.dumps({"id": key, "source_hash": entry["source_hash"]}, ensure_ascii=False)
            records.append(f"<!-- ccg-en: {meta} -->\n{saved[1].strip()}\n")
            bodies.append(saved[1].strip())
        briefs[target] = "\n\n".join(bodies)
        if operation == "commit":
            writes[target] = "\n".join(records)
        elif operation == "prepare" and stale and len(records) == len(parts):
            writes[target] = "\n".join(records)
            pruned.extend(stale)
    if updates:
        raise RedactionError("unknown_english_entry")
    return briefs, writes, pending, quoted, pruned


def cmd_english(args):
    workdir = resolve_workdir(args.workdir)
    ccg_dir = ensure_ccg_dir(workdir)
    updates, inputs = _translations(args) if args.operation == "commit" else (None, {})
    _, snapshot = _try_load_state(workdir)
    decisions = ccg_dir / "decisions.md"
    decision_source = decisions.read_bytes() if decisions.is_file() else None
    with _locked_vault(workdir) as vault:
        if inputs:
            vault.data.setdefault("prepared_inputs", {}).update(inputs)
        _reserve_files(vault, workdir, _resolve_claude_add_dirs(args.add_dir))
        vault.finish_reservations()
        sources = _brief_sources(ccg_dir, getattr(args, "task_id", None))
        if updates is not None:
            # Task-scoped prepares may intentionally leave unrelated resumes untranslated.
            sources = {path: parts for path, parts in sources.items()
                       if parts[0][1] != "resume" or parts[0][0] in updates}
        _, writes, pending, quoted, pruned = _english_briefs(vault, sources, args.operation, updates)
        for path, content in writes.items():
            _atomic_write_text(path, content)
        output = {"ok": True, "entries": pending, "written": list(map(str, writes)),
                  "generation": vault.generation, "quoted_cjk_literals": quoted}
        if pruned:
            output["pruned"] = pruned
    if ((snapshot or {}).get("english_sync_required") and decisions.with_suffix(".en.md") in writes
            and decision_source is not None):
        def mark_synced(state):
            if not decisions.is_file() or decisions.read_bytes() != decision_source:
                raise _NoStateWrite({"saved": False})
            state["english_sync_required"] = False

        output.update(_state_result(_update_workflow(workdir, snapshot, mark_synced)))
    return _emit(output)


def _has_active_standins(vault, text: str) -> bool:
    for key in _counter(text):
        if key in vault.reverse:
            return True
        host = _HOST_ALIAS.search(key)
        if host and host[1].lower() in vault.reverse:
            return True
        match = _TOKEN.fullmatch(key)
        if match and match["ip"]:
            addr = _address(match)
            if addr is not None and not hasattr(addr, "network_address") and str(addr) in vault.reverse:
                return True
    return False


_STANDIN_NOTE = """Some identifiers were replaced before this prompt reached you. Addresses in
the listed ranges and ccgv-h* hosts are synthetic stand-ins; CCGV_* tokens are
opaque. Keep them unchanged and do not create new ones. Vendor or region
details may be withheld; ask if they affect the answer.
Reply in Simplified Chinese."""
_DISK_NOTE = ("Workspace files on disk are NOT redacted and keep original values, "
              "which may differ from the synthetic stand-ins in this prompt.")


def _redacted_prompt(args, workdir, prompt, harness, add_dirs, sandbox, paths, mode, *, scoped_prompt):
    ccg_dir = workdir / ".ccg"
    prompt_file = Path(args.prompt_file).expanduser().resolve() if args.prompt_file else None
    with _locked_vault(workdir) as vault:
        _reserve_files(vault, workdir, add_dirs)
        sources = _brief_sources(ccg_dir, prompt_file=prompt_file, executing=True)
        resume = next((p for p in sources if p.suffix == ".txt"), None)
        if prompt_file and prompt_file.match("resume_*_prompt.en.txt") and not resume:
            raise RedactionError("missing_resume_source")
        if not resume:
            vault.reserve(prompt, prepared=True)
        vault.reserve(scoped_prompt(""), prepared=True)
        vault.finish_reservations()
        if args.resume_session and vault.data["sessions"].get(args.resume_session, 1) != vault.generation:
            raise RedactionError("vault_generation_changed", "START_NEW_CLAUDE_SESSION")
        briefs, _, _, _, _ = _english_briefs(vault, sources, "execute")
        if resume:
            prompt = briefs.pop(resume)
        else:
            _quoted_literals(prompt)
        sections = [scoped_prompt(prompt)]
        for path, body in briefs.items():
            heading = "Workflow goal" if path.name == "goal.en.md" else "Confirmed User Decisions & BTW Constraints (MUST FOLLOW)"
            sections.append(f"## {heading}\n{body}")
        combined = _inject_ccg_protocol_and_decisions(
            "\n\n---\n\n".join(sections), ccg_dir, bool(args.resume_session), harness, english=True,
        )
        if sandbox["mode"] == "mapped":
            combined = _rewrite_prompt_paths_for_sandbox(combined, paths)
            if not args.resume_session or sandbox["refs"]:
                combined = _claude_sandbox_note(sandbox) + "\n\n---\n\n" + combined
        safe = vault.redact(combined, prepared=True)
        literals = _quoted_literals(safe)
        has_active = _has_active_standins(vault, safe)
        note = _STANDIN_NOTE + "\n" + ", ".join(_STANDIN_RANGES)
        if mode == "read-only":
            note += "\n" + _DISK_NOTE
        report = vault.report()
        report["quoted_cjk_literals"] = literals
    if (report["replacements"] or has_active) and mode == "workspace-write":
        raise RedactionError("redacted_workspace_write", "USE_READ_ONLY_OR_DISABLE_REDACTION", redaction=report)
    return vault, safe + "\n\n" + note + "\n", report


def cmd_claude_exec(args: argparse.Namespace) -> int:
    """Run a scoped headless Claude Code CLI task (Lead Architect Tier 1) with exit-42 fallback."""
    run = _TaskRun(args)
    workdir = run.workdir
    ccg_dir = ensure_ccg_dir(workdir)

    redact = (args.claude_policy or CLAUDE_ISOLATION_GUARD) == "redact"
    try:
        prompt = Path(args.prompt_file).expanduser().read_text(encoding="utf-8") if args.prompt_file else args.prompt
    except (OSError, ValueError) as exc:
        if redact:
            raise RedactionError("unreadable_prompt", _STATE_ACTION) from exc
        raise

    if not prompt or not prompt.strip():
        raise RunnerError(2, "empty_prompt")

    if not redact:
        prompt = run.scoped_prompt(prompt)
    info = run.info
    raw_dirs = args.add_dir or []
    effective_sandbox = args.sandbox or "workspace-write"
    if redact and (info["role"] or "").partition(".")[0] == "planning":
        if args.sandbox == "workspace-write":
            raise RunnerError(2, "redacted_planning_requires_read_only")
        effective_sandbox = "read-only"
    if args.resume_session:
        state = run.snapshot
        if state:
            saved_sandbox = state.get("claude_session_sandboxes", {}).get(args.resume_session)
            if args.sandbox is None and saved_sandbox == "read-only":
                effective_sandbox = "read-only"
            if not raw_dirs:
                raw_dirs = _saved_claude_add_dirs(state, args.resume_session, args.task_id)

    def isolation_block(triggers: list[str]) -> int:
        return _emit_claude_isolation_block(
            info=info,
            workdir=workdir,
            ccg_dir=ccg_dir,
            task_id=args.task_id,
            sandbox=effective_sandbox,
            prompt=prompt,
            triggers=triggers,
            recommended_model=args.carbon_model,
            snapshot=run.snapshot,
        )

    if args.isolate_claude or args.claude_policy == "isolate":
        return isolation_block(["flag:--isolate-claude"])

    if effective_sandbox == "read-only" and args.permission_mode not in (None, "plan"):
        raise RunnerError(2, "conflicting_readonly_permission_mode", sandbox=effective_sandbox,
                          permission_mode=args.permission_mode)

    def argument_block(reason: str, triggers: list[str]) -> int:
        return _emit(_result(
            EXIT_CN_POLICY_GEMINI_ONLY, **info, claude_isolation_blocked=True, blocked_engine="claude-cli",
            reason=reason, triggers=triggers, action="CORRECT_ARGUMENTS_AND_RETRY",
        ), EXIT_CN_POLICY_GEMINI_ONLY)

    # Consultation restrictions also apply to directories restored on resume.
    if args.sanitized_consult:
        triggers = []
        if effective_sandbox != "read-only":
            triggers.append("sanitized_consult_requires_read_only")
        if raw_dirs:
            triggers.append("sanitized_consult_forbids_add_dir")
        if triggers:
            reason = "sanitized_consult_disallows_add_dir" if raw_dirs else triggers[0]
            return argument_block(reason, triggers)

    perm_mode = args.permission_mode or ("plan" if effective_sandbox == "read-only" else CLAUDE_WRITE_PERMISSION_MODE)
    config = _claude_sandbox_config()
    readonly = perm_mode == "plan"
    try:
        add_dirs = _resolve_claude_add_dirs(raw_dirs)
        sandbox, replacements = _prepare_claude_sandbox(config, workdir, add_dirs, readonly)
    except PermissionError as exc:
        return argument_block(str(exc), [str(exc)])
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise RunnerError(2, "invalid_add_dir", diagnostic=str(exc)) from None
    cli_dirs = list(sandbox["refs"].values())
    mapped = sandbox["mode"] == "mapped"
    writable_refs = not mapped and effective_sandbox == "workspace-write"
    sandbox["refs_access"] = "read-write" if writable_refs else "read-only"
    warn_add_dir = writable_refs and bool(cli_dirs)
    if warn_add_dir:
        info.setdefault("warnings", []).append("direct_add_dir_not_readonly")
    effective_prompt = prompt if redact else _inject_ccg_protocol_and_decisions(
        prompt, ccg_dir, is_resume=bool(args.resume_session), harness=info["harness"]
    )
    # Check both user-supplied paths and symlink targets before replacing host paths.
    claude_isolated, isolation_triggers = _check_claude_isolation_policy(
        workdir,
        effective_prompt,
        *raw_dirs,
        *cli_dirs,
        sanitized_consult=args.sanitized_consult,
        policy=args.claude_policy,
    )
    if claude_isolated:
        return isolation_block(isolation_triggers)

    vault = None
    if redact:
        vault, effective_prompt, info["redaction"] = _redacted_prompt(
            args, workdir, prompt, info["harness"], add_dirs, sandbox, replacements, effective_sandbox,
            scoped_prompt=run.scoped_prompt,
        )
        prompt = effective_prompt.rsplit("\n\n" + _STANDIN_NOTE, 1)[0]

    if info["harness"] == "antigravity":
        quotas = _load_swarm_quotas(args.swarm_models_json, args.swarm_models_file)
        fb_tier, fb_model, fb_action = _resolve_claude_fallback_target(
            workdir, quotas, args.opus_model, args.carbon_model
        )
        fb_engine = "swarm-opus" if fb_tier == 2 else "carbon"
    else:
        fb_tier, fb_model, fb_engine, fb_action = 2, "host", "host", "FALLBACK_TO_HOST"

    def fallback(reason: str, **details) -> int:
        return _emit_claude_fallback(
            run=run,
            info=info,
            workdir=workdir,
            ccg_dir=ccg_dir,
            task_id=args.task_id,
            sandbox=effective_sandbox,
            prompt=effective_prompt if vault else prompt,
            fallback_tier=fb_tier,
            fallback_model=fb_model,
            action=fb_action,
            fallback_engine=fb_engine,
            reason=reason,
            redact=bool(vault),
            **details,
        )

    if args.simulate_quota_error or _env_bool("CCG_SIMULATE_CLAUDE_QUOTA"):
        return fallback("quota_exhausted", diagnostic="simulated_claude_quota_exhausted")

    cooldown = _cooldown(run.snapshot, "claude", args.retry_claude)
    if cooldown is not None:
        return fallback("cooldown_active", diagnostic=cooldown.get("diagnostic") or cooldown.get("reason"))

    env, active_proxy = build_codex_env()
    env["CCG_HARNESS"] = "claude-code"
    env, claude_stream_env = _apply_claude_streaming_env(env)
    if vault:
        # Do not pass the vault location or copies of prompt secrets through inherited variables,
        # while preserving essential runtime/system/proxy environment variables.
        sensitive = [value.lower() for value in vault.sensitive if len(value) >= 5]
        keep = _CLAUDE_ENV_KEEP | {k.upper() for k in claude_stream_env}
        env = {
            k: v for k, v in env.items()
            if k.upper() not in _CLAUDE_ENV_STRIP
            and (k.upper() in keep or not any(val in v.lower() for val in sensitive))
        }
    try:
        claude_bin, claude_ver = find_claude_binary(workdir, probe_env=env if vault else None)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return fallback("binary_missing", diagnostic=str(exc))

    if mapped and readonly:
        env[config["ro_env"]] = "1"
    else:
        env.pop(config["ro_env"], None)
    if mapped and not redact:
        effective_prompt = _rewrite_prompt_paths_for_sandbox(effective_prompt, replacements)
        if not args.resume_session or sandbox["refs"]:
            effective_prompt = _claude_sandbox_note(sandbox) + "\n\n---\n\n" + effective_prompt

    cmd = [
        claude_bin,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        perm_mode,
        "--effort",
        args.effort,
    ]
    if sandbox["requested_tools"] is not None:
        cmd.extend(["--tools", sandbox["requested_tools"]])
    for host_dir in cli_dirs:
        cmd.extend(["--add-dir", host_dir])
    if not getattr(args, "no_partial_messages", False):
        cmd.append("--include-partial-messages")
    if perm_mode == "plan":
        cmd.extend(["--permission-prompts", "none"])
    if args.model:
        cmd.extend(["--model", args.model])
    if args.resume_session:
        cmd.extend(["--resume", args.resume_session])
    if args.ephemeral:
        cmd.append("--no-session-persistence")

    stall_timeout_sec = _effective_timeout(
        getattr(args, "stall_timeout", DEFAULT_CLAUDE_STALL_TIMEOUT_SECONDS)
    )
    heartbeat_sec = max(0, int(getattr(args, "heartbeat_interval", DEFAULT_CLAUDE_HEARTBEAT_SECONDS)))
    run.begin(write=not readonly)
    try:
        proc_rc, _, proc_stderr, parsed, timed_out = _run_claude_streaming(
            cmd=cmd, workdir=workdir, env=env, prompt_text=effective_prompt,
            timeout_sec=_effective_timeout(args.timeout), stall_timeout_sec=stall_timeout_sec,
            heartbeat_sec=heartbeat_sec,
        )
    except OSError as exc:
        return fallback("binary_missing", diagnostic=str(exc))
    run.started = True
    info["reported_model"] = parsed["reported_model"]
    effective_exit, status, reason = _model_outcome(
        proc_rc, parsed["result"], completed=parsed["completed"], failed=parsed["is_error"],
        timed_out=timed_out or bool(parsed.get("stalled")),
    )
    diagnosis, quota = _diagnostic_outcome(
        effective_exit, "\n".join([*parsed["errors"], proc_stderr]), timed_out or bool(parsed.get("stalled")),
    )
    if diagnosis:
        reason = diagnosis
    if quota:
        effective_exit = EXIT_QUOTA_EXHAUSTED
    if parsed["errors"] and effective_exit == 0:
        info.setdefault("warnings", []).extend(parsed["errors"])

    session_id = parsed["session_id"] or args.resume_session
    agent_msg = parsed["result"]
    if vault:
        if session_id:
            with _locked_vault(workdir) as current:
                current.data["sessions"][session_id] = vault.generation
        agent_msg = vault.restore(agent_msg)
        proc_stderr = vault.restore(proc_stderr)
        prompt = vault.restore(prompt)
        info["redaction"]["unresolved"] = sorted(vault.unresolved)
    safe_id = sanitize_id(args.task_id)
    report_path = ccg_dir / "tasks" / f"{safe_id}.md"
    sandbox["init_tools"] = parsed.get("init_tools")
    proxy_label = "managed-by-sandbox-wrapper" if mapped else (active_proxy or "inherited")

    report_md = "\n".join(
        [
            f"# Claude Code CLI Task Report: `{args.task_id}`",
            "",
            f"- **Timestamp**: {now_iso()}",
            f"- **Workdir**: `{workdir}`",
            f"- **Claude Binary**: `{claude_bin}` ({claude_ver})",
            f"- **Model**: `{args.model or 'default'}` | **Effort**: `{args.effort}` | **Sandbox**: `{effective_sandbox}` (`{perm_mode}`)",
            f"- **Claude Sandbox**: `{json.dumps(sandbox, ensure_ascii=False)}`",
            *(["- **警告** `direct_add_dir_not_readonly`，直接写入模式下 `--add-dir` 目录可写，没有只读限制。"]
              if warn_add_dir else []),
            f"- **Proxy**: `{proxy_label}`",
            f"- **Session ID**: `{session_id or 'none'}`",
            f"- **Exit Code**: `{effective_exit}`",
            f"- **Child Exit Code**: `{proc_rc}`",
            f"- **Cost USD**: `{parsed['total_cost_usd']}`",
            f"- **Usage**: `{json.dumps(parsed['usage'], ensure_ascii=False)}`",
            f"- **Stream Watchdog Env**: `{json.dumps(claude_stream_env, ensure_ascii=False)}`",
            f"- **Stream Metrics**: `{json.dumps(parsed.get('stream_metrics'), ensure_ascii=False)}`",
            "",
            "## Prompt",
            _markdown_code(prompt),
            "",
            "## Agent Response",
            agent_msg or "(empty response)",
            "",
            *(
                ["## Errors / Stderr", "```text", proc_stderr.strip(), "```"]
                if (effective_exit != 0 and proc_stderr.strip())
                else []
            ),
        ]
    )
    report_path = run.report(report_path, report_md)
    if quota:
        return fallback(
            "quota_exhausted", diagnostic=quota, child=proc_rc, session=session_id,
            report=report_path, add_dirs=cli_dirs, cache_session=not args.ephemeral,
        )
    return run.finish(
        effective_exit, child=proc_rc, status=status, reason=reason, text=agent_msg,
        action="CHECK_MODEL_OR_EFFORT" if diagnosis == "invalid_model_or_effort" else None,
        report=report_path, session=session_id, cache_session=not args.ephemeral,
        sandbox=effective_sandbox, add_dirs=cli_dirs,
        quota="ok" if effective_exit in (0, EXIT_NEEDS_USER_DECISION) else None,
        session_id=session_id, report_path=str(report_path),
        total_cost_usd=parsed["total_cost_usd"], usage=parsed["usage"], is_error=parsed["is_error"],
        stalled=bool(parsed.get("stalled")), claude_sandbox=sandbox,
        stream_metrics=parsed.get("stream_metrics"), agent_message=agent_msg,
    )

def _emit_neon_exec_fallback(
    run: _TaskRun,
    workdir: Path,
    ccg_dir: Path,
    task_id: str,
    sandbox: str,
    prompt: str,
    neon_model: str,
    info: dict,
    reason: str,
    *, diagnostic=None, child=None, thread=None, report=None,
) -> int:
    """Write the Codex exec fallback bundle and return exit code 42."""
    if info["harness"] == "antigravity":
        fallback_engine, fallback_model = "swarm-neon", neon_model
        label, action = "Neon", "SPAWN_SWARM_NEON_WORKER"
    else:
        fallback_engine, fallback_model = _gemini_or_host(workdir)
        label = fallback_engine
        action = "FALLBACK_TO_GEMINI_API" if fallback_engine == "gemini-api" else "FALLBACK_TO_HOST"
    safe_id = sanitize_id(task_id)
    fb_path = ccg_dir / "tasks" / f"{safe_id}_neon_fallback_prompt.md"
    expected_report = ccg_dir / "tasks" / f"{safe_id}.md"

    if fallback_engine == "gemini-api":
        lines = [
            f"# `gemini-exec` 只读代码草稿（`{task_id}`）",
            "",
            f"目标模型为 `{fallback_model}`。本次只返回文本，不能修改本地文件、执行 shell 命令或运行测试。",
            "原任务仅用于说明需求。即使其中要求直接操作工作区，也请只提供以下内容。",
            "",
            "1. 按文件路径给出完整代码草稿或可应用的补丁块（unified diff）。缺少必要上下文时，列出需要补充的内容。",
            "2. 给出测试清单，写明建议命令和预期结果。不要声称已执行。",
            "3. 宿主（host）负责审查草稿，在原任务权限范围内将修改写入本地磁盘并运行测试。",
            "",
            "## 原任务",
        ]
    else:
        lines = [
            f"# {label} Fallback Task Brief: `{task_id}`",
            "",
            f"- **Workdir**: `{workdir}`",
            f"- **Task ID**: `{task_id}`",
            f"- **Target Model**: `{fallback_model}`",
            f"- **Sandbox Policy**: `{sandbox}`",
            f"- **Fallback Reason**: `{reason}`",
            f"- **Expected Report Path**: `{expected_report}`",
            "",
            f"## Instructions for {label} Worker",
            f"1. Respect the sandbox policy (`{sandbox}`: if `read-only`, do NOT modify workspace files).",
            "2. Execute the exact engineering task below inside the workdir.",
            f"3. Save a concise Markdown completion summary (changed files, verification commands, outcome) to `{expected_report}`.",
            "",
            "## Original Task Prompt",
        ]
    fb_path = run.report(fb_path, "\n".join([*lines, prompt.strip(), ""]))
    return run.finish(
        EXIT_QUOTA_EXHAUSTED, status="fallback_pending", reason=reason, action=action,
        quota=reason if reason == "quota_exhausted" else None, diagnostic=diagnostic,
        child=child, thread=thread, report=report, cache_session=not run.args.ephemeral,
        fallback_engine=fallback_engine, fallback_model=fallback_model,
        quota_exhausted=reason in ("quota_exhausted", "cooldown_active"),
        fallback_prompt_file=str(fb_path), expected_report_path=str(expected_report),
        report_path=str(report) if report else None, thread_id=thread,
    )

def _codex_options(args):
    return ["--ignore-user-config", "-m", args.model,
            "-c", f"model_reasoning_effort={json.dumps(args.effort)}",
            "-c", f"service_tier={json.dumps(args.service_tier)}"]


def _prepare_codex(run, fallback):
    args = run.args
    if args.simulate_quota_error or _env_bool("CCG_SIMULATE_CODEX_QUOTA"):
        return None, fallback("quota_exhausted", diagnostic="simulated_codex_quota_exhausted")
    if not _codex_auth_source():
        return None, fallback("policy_blocked", diagnostic="codex_not_logged_in")
    account = check_codex_personal_account()
    if not account["ok"]:
        return None, fallback("policy_blocked", diagnostic=f"codex_personal_account_guard: {account['reason']}")
    if _cooldown(run.snapshot, "codex", args.retry_codex):
        return None, fallback("cooldown_active")
    try:
        binary = find_codex_binary(run.workdir)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return None, fallback("binary_missing", diagnostic=str(exc))
    return binary, None


def _codex_outcome(run, proc, timed_out, parsed):
    code, status, reason = _model_outcome(
        proc.returncode, parsed["agent_message"], completed=parsed["completed"],
        failed=parsed["failed"], timed_out=timed_out,
    )
    diagnostics = "\n".join([*parsed["errors"], proc.stderr])
    diagnosis, quota = _diagnostic_outcome(code, diagnostics, timed_out)
    if timed_out and proc.stdout.strip():
        diagnostics += "\n\nCaptured stdout before timeout:\n" + proc.stdout.strip()
    if quota:
        code, status = EXIT_QUOTA_EXHAUSTED, "fallback_pending"
    if code in (0, EXIT_NEEDS_USER_DECISION) and parsed["errors"]:
        run.info.setdefault("warnings", []).extend(parsed["errors"])
    run.info["reported_model"] = parsed["reported_model"]
    return code, status, diagnosis or reason, quota, diagnostics


def _model_report(title, run, code, proc, body, diagnostics, **metadata):
    return "\n".join([
        f"# {title}", "", f"- **Timestamp**: {now_iso()}", f"- **Workdir**: `{run.workdir}`",
        f"- **Exit Code**: `{code}`", f"- **Child Exit Code**: `{proc.returncode}`",
        *(f"- **{key}**: `{value}`" for key, value in metadata.items()),
        "", body, "",
        *(["## Errors / Stderr", "```text", diagnostics.strip(), "```", ""] if diagnostics.strip() else []),
    ])


def cmd_codex_exec(args: argparse.Namespace) -> int:
    run = _TaskRun(args)
    workdir = run.workdir
    ccg_dir = ensure_ccg_dir(workdir)
    prompt = Path(args.prompt_file).expanduser().read_text(encoding="utf-8") if args.prompt_file else args.prompt
    if not prompt or not prompt.strip():
        raise RunnerError(2, "empty_prompt")
    prompt = run.scoped_prompt(prompt)

    def fallback(reason, **details):
        return _emit_neon_exec_fallback(
            run, workdir, ccg_dir, args.task_id, args.sandbox, prompt, args.neon_model, run.info, reason,
            **details,
        )

    binary, early = _prepare_codex(run, fallback)
    if early is not None:
        return early
    codex_bin, codex_ver = binary
    env, proxy = build_codex_env()
    env["CCG_HARNESS"] = "codex"
    cmd = [codex_bin, "exec"]
    sandbox = args.sandbox
    if args.resume_session:
        cmd.append("resume")
        sandbox = "inherited session settings (unverified)"
        run.info.setdefault("warnings", []).append(
            f"Codex resumes the existing session. The requested {args.sandbox} sandbox cannot be verified."
        )
    cmd.extend(_codex_options(args))
    if not args.resume_session:
        cmd.extend(["-s", args.sandbox])
    cmd.extend(["--json", *_git_flag(workdir)])
    if args.ephemeral:
        cmd.append("--ephemeral")
    if args.resume_session:
        cmd.append(args.resume_session)
    cmd.append("-")
    effective = _inject_ccg_protocol_and_decisions(
        prompt, ccg_dir, is_resume=bool(args.resume_session), harness=run.info["harness"],
    )
    run.begin(write=args.sandbox == "workspace-write" or bool(args.resume_session))
    try:
        proc, timed_out = _capture_model(cmd, workdir, env, args.timeout, effective)
    except OSError:
        return fallback("binary_missing")
    run.started = True
    parsed = _parse_codex_jsonl(proc.stdout)
    code, status, reason, quota, diagnostics = _codex_outcome(run, proc, timed_out, parsed)
    thread = parsed["thread_id"] or args.resume_session
    text = parsed["agent_message"]
    path = ccg_dir / "tasks" / f"{run.safe_id}.md"
    report = _model_report(
        f"Codex Task Report: `{args.task_id}`", run, code, proc,
        f"## Prompt\n\n{_markdown_code(prompt)}\n\n## Agent Response\n\n{text}",
        diagnostics, Model=args.model, Effort=args.effort, Sandbox=sandbox,
        **{"Service Tier": args.service_tier, "Codex Binary": f"{codex_bin} ({codex_ver})",
           "Thread ID": thread, "Proxy": proxy or "inherited"},
    )
    path = run.report(path, report)
    if quota:
        return fallback("quota_exhausted", diagnostic=quota, child=proc.returncode, thread=thread, report=path)
    return run.finish(
        code, child=proc.returncode, status=status, reason=reason, text=text, report=path, thread=thread,
        action="CHECK_MODEL_OR_EFFORT" if reason == "invalid_model_or_effort" else None,
        cache_session=not args.ephemeral, quota="ok" if code in (0, EXIT_NEEDS_USER_DECISION) else None,
        thread_id=thread, report_path=str(path), usage=parsed["usage"], errors=parsed["errors"],
        agent_message=text, sandbox=sandbox,
    )


def _emit_neon_review_fallback(
    run: _TaskRun,
    workdir: Path,
    ccg_dir: Path,
    mode: str,
    target: str | None,
    custom_prompt: str | None,
    neon_model: str,
    info: dict,
    reason: str,
    *, diagnostic=None, child=None, thread=None, report=None, files=None,
) -> int:
    """Write the Codex review fallback bundle and return exit code 42."""
    if info["harness"] == "antigravity":
        fallback_engine, fallback_model = "swarm-neon", neon_model
        label, action = "Neon", "SPAWN_SWARM_NEON_REVIEWER"
    else:
        fallback_engine, fallback_model = (
            _gemini_or_host(workdir, review=True) if mode in ("uncommitted", "base") else ("host", "host")
        )
        label = fallback_engine
        action = "FALLBACK_TO_GEMINI_API" if fallback_engine == "gemini-api" else "FALLBACK_TO_HOST"
    fb_review_path = ccg_dir / "reviews" / f"neon_fallback_review_{now_slug()}-{run.attempt_id}.md"
    latest_path = ccg_dir / "reviews" / "latest.md"
    plan_path = ccg_dir / "plan.md"

    git_cmd_hint = {
        "uncommitted": f"`git -C \"{workdir}\" status --short` and `git -C \"{workdir}\" diff` (plus inspect untracked files)",
        "base": f"`git -C \"{workdir}\" diff {target}...HEAD`",
        "commit": f"`git -C \"{workdir}\" show {target}`",
        "prompt-only": f"inspect the workspace files under `{workdir}`",
    }[mode]

    lines = [
        f"# {label} Fallback Cross-Model Code Review Brief",
        "",
        f"- **Workdir**: `{workdir}`",
        f"- **Mode**: `{mode}`" + (f" (`{target}`)" if target else ""),
        f"- **Target Reviewer Model**: `{fallback_model}`",
        f"- **Fallback Reason**: `{reason}`",
        f"- **Plan File**: `{plan_path}`",
        "- **Promotion**: Use checkpoint --promote-review with the validated review report.",
        "",
        f"## Review Instructions for {label} Reviewer",
        f"1. Read-only audit: do NOT edit source code. Inspect changes via {git_cmd_hint}.",
        f"2. Cross-check implementation against `{plan_path}` (API contracts, edge cases, security, concurrency/error handling, missing tests).",
        "3. Format findings by severity: **Critical / Major / Minor / Verdict (APPROVE or REQUEST_CHANGES)** with exact `file:line` references.",
        "4. Save the full Markdown review report to its own file with a `- **Exit Code**: 0` header on success.",
    ]
    if custom_prompt and custom_prompt.strip():
        lines.extend(["", "## Additional Review Focus", custom_prompt.strip()])
    lines.append("")

    fb_review_path = run.report(fb_review_path, "\n".join(lines))
    return run.finish(
        EXIT_QUOTA_EXHAUSTED, status="fallback_pending", reason=reason, action=action,
        quota=reason if reason == "quota_exhausted" else None, diagnostic=diagnostic,
        child=child, thread=thread, report=report, fallback_engine=fallback_engine, fallback_model=fallback_model,
        mode=mode, quota_exhausted=reason in ("quota_exhausted", "cooldown_active"),
        fallback_prompt_file=str(fb_review_path), expected_latest_path=str(latest_path),
        review_path=str(report) if report else None, thread_id=thread, files_in_scope=files or [],
    )

_REVIEW_FENCE = re.compile(r"(?m)^ {0,3}(`{3,}|~{3,})([^\r\n]*)(?:\r?\n|$)")


def _markdown_code(text):
    width = max((len(match[0]) + 1 for match in re.finditer(r"`{3,}", text)), default=3)
    fence = "`" * width
    return f"{fence}text\n{text.strip()}\n{fence}"


def _mask_review_fences(text):
    """Blank fenced code while preserving heading offsets into the Markdown."""
    chunks = []
    opening = None
    end = 0
    for match in _REVIEW_FENCE.finditer(text):
        marker, tail = match.groups()
        if opening is None:
            if marker[0] == "~" or "`" not in tail:
                opening = match
        elif marker[0] == opening[1][0] and len(marker) >= len(opening[1]) and not tail.strip():
            chunks.extend((text[end:opening.start()], re.sub(r"[^\r\n]", " ", text[opening.start():match.end()])))
            end = match.end()
            opening = None
    if opening is None:
        chunks.append(text[end:])
    else:
        chunks.extend((text[end:opening.start()], re.sub(r"[^\r\n]", " ", text[opening.start():])))
    return "".join(chunks)


def _review_verdict(text):
    labels = re.findall(
        r"(?im)^[>#*_` \t-]*(?:verdict|结论)[*_\x60 \t]*[：:]?[*_\x60 \t]*"
        r"(?:\r?\n[*_\x60 \t]*)?(request[ _-]changes|pass_with_minor|approve|pass|block|unknown)\b",
        _mask_review_fences(text),
    )
    values = {"approve": "approve", "pass": "approve", "pass_with_minor": "approve",
              "block": "request_changes", "request_changes": "request_changes", "unknown": "unknown"}
    votes = {values[label.lower().replace(" ", "_").replace("-", "_")] for label in labels}
    return votes.pop() if len(votes) == 1 else "unknown"


def _validated_review_file(workdir, filename):
    path = Path(filename).expanduser()
    if not path.is_absolute():
        path = workdir / path
    if not path.is_file() or path.is_symlink():
        raise RunnerError(2, "invalid_review_file")
    text = path.read_text(encoding="utf-8")
    prose = _mask_review_fences(text)
    header, response = prose, text
    prompt_start = prose.find("\n## Prompt\n")
    response_start = prose.find("\n## Agent Response\n", max(0, prompt_start))
    findings_start = prose.find("\n## Review Findings\n")
    if prompt_start >= 0:
        if response_start <= prompt_start:
            raise RunnerError(2, "invalid_review_file")
        header = prose[:prompt_start]
        response_start += len("\n## Agent Response\n")
    elif findings_start >= 0:
        header = prose[:findings_start]
        response_start = findings_start + len("\n## Review Findings\n")
    else:
        response_start = 0
    response_end = prose.find("\n## Errors / Stderr\n", max(0, response_start - 1))
    end_idx = response_end if response_end >= 0 else None
    response = text[response_start:end_idx]
    response_prose = prose[response_start:end_idx]
    exits = re.findall(r"(?im)^- \*\*Exit Code\*\*:[ \t]*`?(-?\d+)`?[ \t]*$", header)
    if exits != ["0"] or _review_verdict(response) == "unknown" or DECISION_BLOCK_RE.search(response_prose):
        raise RunnerError(2, "invalid_review_file")
    return text


def _review_git(workdir, *args):
    try:
        proc = _git(workdir, *args)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunnerError(2, "review_git_failed", diagnostic=str(exc)) from None
    if proc.returncode:
        raise RunnerError(2, "invalid_review_target", diagnostic=proc.stderr.strip())
    return proc.stdout


def _review_scope(workdir, mode, target):
    if mode == "prompt-only":
        return [], [], False
    if mode in ("base", "commit") and not target:
        raise RunnerError(2, "review_target_required")
    _review_git(workdir, "rev-parse", "--show-toplevel")
    diff = ["diff", "--relative", "--no-ext-diff", "--no-textconv", "--no-renames"]
    unborn = False
    if mode in ("base", "commit"):
        ref = _review_git(workdir, "rev-parse", "--verify", "--end-of-options", f"{target}^{{commit}}").strip()
        if mode == "base":
            _review_git(workdir, "merge-base", ref, "HEAD")
            diff.append(f"{ref}...HEAD")
        else:
            diff = ["show", "--format=", "--relative", "--no-ext-diff", "--no-textconv", "--no-renames", ref]
    elif mode == "staged":
        diff.append("--cached")
    else:
        try:
            _review_git(workdir, "rev-parse", "--verify", "HEAD^{commit}")
        except RunnerError as exc:
            if exc.reason != "invalid_review_target":
                raise
            branch = _review_git(workdir, "symbolic-ref", "-q", "HEAD").strip()
            if _git(workdir, "show-ref", "--verify", "--quiet", branch).returncode != 1:
                raise
            unborn = True
        diff.append("--cached" if unborn else "HEAD")
    names = _review_git(workdir, *diff, "--name-only", "-z", "--", ".").split("\0")
    return diff, [name for name in names if name and ".ccg" not in Path(name).parts], unborn


def cmd_codex_review(args: argparse.Namespace) -> int:
    run = _TaskRun(args, task_id=f"review_{args.mode}")
    workdir = run.workdir
    _, files, unborn = _review_scope(workdir, args.mode, args.target)
    ccg_dir = ensure_ccg_dir(workdir)
    if args.mode == "uncommitted":
        files.extend(name for name in _review_git(workdir, "ls-files", "--others", "--exclude-standard",
                                                "-z", "--", ".").split("\0")
                     if name and ".ccg" not in Path(name).parts)
        files = list(dict.fromkeys(files))
    scope = {
        "prompt-only": "the project files",
        "uncommitted": ("the staged changes (`git diff --cached`) and untracked files"
                        if unborn else "the staged and unstaged changes, including untracked files"),
        "base": f"the changes relative to `{args.target}`",
        "commit": f"commit `{args.target}`",
    }[args.mode]
    prompt = (
        f"Review {scope} in `{workdir}`. Check correctness, edge cases, concurrency, "
        "API contracts and missing tests. Report Critical, Major and Minor findings with file:line references. "
        "End with Verdict: APPROVE or Verdict: REQUEST_CHANGES."
    )
    if args.prompt:
        prompt += "\n\nAdditional review focus\n" + args.prompt
    plan = ccg_dir / "plan.md"
    if plan.is_file():
        prompt += "\n\n## Workflow plan\n" + plan.read_text(encoding="utf-8", errors="replace")[:12000]
    prompt = run.scoped_prompt(prompt)

    def fallback(reason, **details):
        return _emit_neon_review_fallback(
            run, workdir, ccg_dir, args.mode, args.target, prompt, args.neon_model, run.info, reason,
            files=files, **details,
        )

    binary, early = _prepare_codex(run, fallback)
    if early is not None:
        return early
    env, proxy = build_codex_env()
    env["CCG_HARNESS"] = "codex"
    codex_bin, codex_ver = binary
    use_native = (args.mode != "prompt-only" and not args.prompt and not run.scope
                  and not plan.exists() and not (ccg_dir / "decisions.md").exists() and not unborn)
    run.begin()
    runner = "codex exec review" if use_native else "codex exec -s read-only"
    try:
        if use_native:
            with tempfile.TemporaryDirectory(prefix="ccg-review-", dir=ccg_dir / "reviews") as temporary:
                output = Path(temporary) / "review.md"
                target = ["--uncommitted"] if args.mode == "uncommitted" else [f"--{args.mode}", args.target]
                cmd = [codex_bin, "exec", "review", *_codex_options(args), "-o", str(output), *target]
                proc, timed_out = _capture_model(cmd, workdir, env, args.timeout)
                body = output.read_text(encoding="utf-8", errors="replace").strip() if output.is_file() else ""
            parsed = _parse_codex_jsonl(proc.stdout)
            parsed.update(completed=proc.returncode == 0, agent_message=body or parsed["agent_message"] or (
                proc.stdout.strip() if not proc.stdout.lstrip().startswith(("{", "[")) else ""))
        else:
            cmd = [codex_bin, "exec", *_codex_options(args), "-s", "read-only", "--json", *_git_flag(workdir), "-"]
            effective = _inject_ccg_protocol_and_decisions(prompt, ccg_dir, False, run.info["harness"])
            proc, timed_out = _capture_model(cmd, workdir, env, args.timeout, effective)
            parsed = _parse_codex_jsonl(proc.stdout)
    except OSError:
        return fallback("binary_missing")
    run.started = True
    code, status, reason, quota, diagnostics = _codex_outcome(run, proc, timed_out, parsed)
    text, thread = parsed["agent_message"], parsed["thread_id"]
    verdict = _review_verdict(text)
    if code == 0 and verdict == "unknown":
        code, status, reason = 1, "incomplete", "unknown_review_verdict"
    latest = ccg_dir / "reviews" / "latest.md"
    path = ccg_dir / "reviews" / f"codex_review_{now_slug()}-{run.attempt_id}.md"
    report = _model_report(
        "Codex Cross-Model Code Review", run, code, proc, f"## Review Findings\n\n{text}", diagnostics,
        Mode=args.mode, Runner=runner, Model=args.model, Effort=args.effort,
        **{"Codex Binary": f"{codex_bin} ({codex_ver})", "Thread ID": thread, "Proxy": proxy or "inherited"},
    )
    path = run.report(path, report)
    if quota:
        return fallback("quota_exhausted", diagnostic=quota, child=proc.returncode, thread=thread, report=path)
    return run.finish(
        code, child=proc.returncode, status=status, reason=reason, text=text, report=path, thread=thread,
        action="CHECK_MODEL_OR_EFFORT" if reason == "invalid_model_or_effort" else None,
        quota="ok" if code in (0, EXIT_NEEDS_USER_DECISION) else None,
        promote=(latest, report, True) if code == 0 else None, updated_latest=False,
        thread_id=thread, mode=args.mode, runner=runner, usage=parsed["usage"], errors=parsed["errors"],
        review_path=str(path), latest_path=str(latest), review=text, verdict=verdict,
        files_in_scope=files, review_passed=code == 0 and verdict == "approve",
    )


def _gemini_process(run, prompt):
    args, workdir = run.args, run.workdir
    env, proxy = build_codex_env()
    env = _load_gemini_api_env(env)
    if not env.get("GEMINI_API_KEY"):
        raise RunnerError(3, "gemini_api_key_missing", engine="gemini-api-cli", ok=False)
    try:
        binary, version = find_gemini_api_binary(env, workdir)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        raise RunnerError(1, "binary_missing", engine="gemini-api-cli", ok=False) from None
    cmd = [binary, "generate", "--stdin", "-m", args.model, "--stream=false", "-o", "json"]
    if args.command == "gemini-exec":
        if args.system:
            cmd.extend(["--system", args.system])
        if args.resume_interaction:
            cmd.extend(["--previous-interaction-id", args.resume_interaction])
        for item in args.input or []:
            cmd.extend(["-i", item])
    saved = run.begin()
    if saved.get("stale_workflow"):
        raise RunnerError(1, "stale_workflow", **_state_result(saved))
    if not _external_gemini_allowed(workdir, review=args.command == "gemini-review"):
        return None, {}, "", 1, "blocked", "external_gemini_not_authorized", {
            "error": "external_gemini_not_authorized", "engine": "gemini-api-cli",
        }
    try:
        proc, timed_out = _capture_model(cmd, workdir, env, args.timeout, prompt)
    except OSError:
        return None, {}, "", 1, "failed", "binary_missing", {}
    run.started = True
    payload = _extract_first_json_object(proc.stdout) or {}
    text = _extract_gemini_api_text(payload).strip()
    completed = payload.get("status") == "completed"
    failed = payload.get("status") in ("failed", "cancelled") or bool(payload.get("error"))
    code, status, reason = _model_outcome(proc.returncode, text, completed=completed, failed=failed, timed_out=timed_out)
    diagnostic = "\n".join([str(payload.get("error") or ""), proc.stderr])
    diagnosis, _ = _diagnostic_outcome(code, diagnostic, timed_out)
    model = payload.get("model")
    run.info["reported_model"] = model if isinstance(model, str) else None
    return proc, payload, text, code, status, diagnosis or reason, {
        "engine": "gemini-api-cli", "gemini_api_version": version, "active_proxy": proxy, "model": args.model,
        "interaction_id": payload.get("id"), "interaction_status": payload.get("status"),
        "usage": payload.get("usage"), "stderr": proc.stderr.strip() if code else "",
    }


def cmd_gemini_exec(args: argparse.Namespace) -> int:
    run = _TaskRun(args)
    if not _external_gemini_allowed(run.workdir, review=False):
        raise RunnerError(1, "external_gemini_not_authorized", ok=False, engine="gemini-api-cli")
    ccg_dir = ensure_ccg_dir(run.workdir)
    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else args.prompt
    if not prompt or not prompt.strip():
        raise RunnerError(2, "empty_prompt")
    prompt = _inject_ccg_protocol_and_decisions(
        run.scoped_prompt(prompt), ccg_dir, bool(args.resume_interaction), run.info["harness"],
    )
    proc, payload, text, code, status, reason, fields = _gemini_process(run, prompt)
    if proc is None:
        return run.finish(code, status=status, reason=reason, ok=False, **fields)
    path = ccg_dir / "tasks" / f"{run.safe_id}_gemini_report.md"
    report = _model_report(
        f"Gemini Task Report: `{args.task_id}`", run, code, proc,
        f"## Prompt\n\n{_markdown_code(prompt)}\n\n## Agent Response\n\n{text}",
        proc.stderr, Model=args.model, **{"Interaction ID": payload.get("id")},
    )
    path = run.report(path, report)
    return run.finish(
        code, status=status, reason=reason, child=proc.returncode, text=text, report=path,
        action="CHECK_MODEL_OR_EFFORT" if reason == "invalid_model_or_effort" else None,
        interaction=payload.get("id") or args.resume_interaction, report_path=str(path),
        ok=code == 0, reply_preview=text[:600], **fields,
    )

_SENSITIVE_UNTRACKED_NAMES = (
    ".env", ".env.*", "*.env", ".envrc", "auth.json", "*credential*", "*secret*", "*token*",
    "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "*.jks", "*.keystore", "*.ppk",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*", ".netrc", "_netrc", ".npmrc", ".pypirc",
    "service-account*.json", "service_account*.json", ".git-credentials", ".ssh", ".aws", ".gnupg",
)
_UNTRACKED_CREDENTIAL = re.compile(
    rb"-----BEGIN .*?PRIVATE KEY-----|sk-[A-Za-z0-9_-]{16,}|"
    rb"AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|"
    rb"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]*)?|"
    rb"(?i:\bbearer\s+[a-z0-9._~+/-]+=*|"
    rb"\b(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|access[_-]?key|client[_-]?secret)"
    rb"""\b["']?\s*[:=](?:\s*(?:"[^"\r\n]{6,}"|'[^'\r\n]{6,}')|"""
    # Unquoted values stay on the assignment line. Exempt only complete placeholders.
    rb"[ \t]*(?!(?:<[^>\r\n]*>|\$\{[^}\r\n]*\}|\$[a-z_]\w*|"
    rb"null|none|true|false|off|on|auto|example|placeholder|your_\S*|changeme|dummy|x{3,}|\*{3,})"
    rb"(?=$|[\s,}\]]))"
    rb"""[^\s"'#;]\S*))"""
)


def _sensitive_untracked_path(relative: Path) -> bool:
    for part in relative.parts:
        name = part.lower()
        if name == ".env.example" or name.startswith(".example."):
            continue
        if any(fnmatchcase(name, pattern) for pattern in _SENSITIVE_UNTRACKED_NAMES):
            return True
    return False


def _untracked_review_diff(workdir: Path, remaining: int) -> tuple[str, bool, list[dict[str, str]], list[str]]:
    """Append bounded UTF-8 previews without following untracked symlinks."""
    names = _review_git(workdir, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    sections = []
    skipped = []
    reviewed = []
    truncated = False
    file_limit = 16 * 1024
    scan_limit = 1024 * 1024
    for raw_name in names.split("\0"):
        if not raw_name:
            continue
        relative = Path(raw_name)
        raw_name = raw_name.encode("utf-8")
        if ".ccg" in relative.parts:
            continue
        # A filename may itself contain a key. Redact it even in the local report.
        safe_name, redactions = _UNTRACKED_CREDENTIAL.subn(b"[redacted]", raw_name)
        name = safe_name.decode("utf-8", errors="backslashreplace")
        if relative.is_absolute() or ".." in relative.parts or "\ufffd" in name or re.search(rb"[\x00-\x1f\x7f]", raw_name):
            skipped.append({"path": name, "reason": "unsafe_path"})
            continue
        if redactions or _sensitive_untracked_path(relative):
            skipped.append({"path": name, "reason": "sensitive_name"})
            continue
        if remaining <= 0:
            skipped.append({"path": name, "reason": "diff_limit"})
            truncated = True
            continue
        path = workdir / relative
        try:
            if path.is_symlink():
                skipped.append({"path": name, "reason": "symlink"})
                continue
            if not path.is_file():
                skipped.append({"path": name, "reason": "not_regular_file"})
                continue
            # Scan before clipping. A credential can span the preview boundary or occur later.
            with path.open("rb") as stream:
                data = stream.read(scan_limit + 1)
            if re.search(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]", data):
                skipped.append({"path": name, "reason": "binary"})
                continue
            if len(data) > scan_limit:
                skipped.append({"path": name, "reason": "oversized"})
                section = f"\n[skipped oversized untracked file: {name}]\n"
                truncated = True
            elif _UNTRACKED_CREDENTIAL.search(data):
                skipped.append({"path": name, "reason": "sensitive_content"})
                section = f"\n[skipped sensitive untracked file: {name}]\n"
            else:
                clipped = len(data) > file_limit
                # A truncated preview may end in the middle of a multibyte character.
                content = codecs.getincrementaldecoder("utf-8")().decode(data[:file_limit], final=not clipped)
                content = content.replace("\r\n", "\n").replace("\r", "\n")
                section = f"\n+++ untracked: {name}\n{content}\n"
                if clipped:
                    section += "... [file truncated] ...\n"
                    truncated = True
        except UnicodeDecodeError:
            skipped.append({"path": name, "reason": "invalid_utf8"})
            continue
        except OSError:
            skipped.append({"path": name, "reason": "read_error"})
            continue
        if len(section) > remaining:
            truncated = True
        if section.startswith("\n+++ untracked: ") and remaining > section.index("\n", 1) + 1:
            reviewed.append(name)
        sections.append(section[:remaining])
        remaining -= len(section)
    return "".join(sections), truncated, skipped, reviewed

def cmd_gemini_review(args: argparse.Namespace) -> int:
    """Run an independent cross-model diff review via official gemini-api CLI."""
    run = _TaskRun(args, task_id=f"gemini_review_{args.mode}")
    workdir = run.workdir
    if args.mode == "base" and not args.target:
        raise RunnerError(2, "review_target_required")
    if not _external_gemini_allowed(workdir, review=True):
        raise RunnerError(1, "external_gemini_not_authorized", ok=False, engine="gemini-api-cli")
    # An uncommitted review can still return a checklist outside Git.
    in_git = args.mode != "uncommitted" or get_git_dir(workdir) is not None
    diff_args, files, _ = _review_scope(workdir, args.mode, args.target) if in_git else ([], [], False)
    ccg_dir = ensure_ccg_dir(workdir)
    reviews_dir = ccg_dir / "reviews"
    diff_text = _review_git(workdir, *diff_args, "--", ".") if in_git else ""
    truncated = False
    max_diff_chars = 100000
    skipped, untracked_files = [], []
    if args.mode == "uncommitted" and in_git:
        untracked, truncated, skipped, untracked_files = _untracked_review_diff(workdir, max_diff_chars - len(diff_text))
        diff_text += untracked
    if len(diff_text) > max_diff_chars or (truncated and len(diff_text) == max_diff_chars):
        marker = "\n\n... [diff truncated at 100,000 chars] ...\n"
        visible = diff_text[:max_diff_chars - len(marker)]
        files = files[:len(re.findall(r"(?m)^diff --git .+\n", visible))]
        untracked_files = [name for name in untracked_files if f"\n+++ untracked: {name}\n" in visible]
        diff_text = visible + marker
        truncated = True

    sections = [
        "你是一位严谨的独立代码评审专家。请使用简体中文对以下变更做质量评审，重点排查：逻辑缺陷、边界条件、数据一致性、并发/异常处理、接口契约违背与遗漏的测试覆盖。",
        "输出格式要求：\n1. Verdict（PASS / PASS_WITH_MINOR / BLOCK）\n2. Critical（必须修复，附文件路径与行号）\n3. Major（强烈建议修复，附文件路径与行号）\n4. Minor（可选改进）\n5. 总结与验证建议",
    ]
    if args.prompt:
        sections.append(f"## 额外评审重点\n{args.prompt.strip()}")

    plan_path = ccg_dir / "plan.md"
    if plan_path.exists():
        plan_text = plan_path.read_text(encoding="utf-8", errors="ignore").strip()
        if plan_text:
            sections.append(f"## 项目计划摘要 (.ccg/plan.md)\n{plan_text[:12000]}")

    dec_path = ccg_dir / "decisions.md"
    if dec_path.exists():
        dec_text = dec_path.read_text(encoding="utf-8", errors="ignore").strip()
        if dec_text:
            sections.append(f"## 已确认决策与约束 (.ccg/decisions.md)\n{dec_text[-6000:]}")

    if diff_text.strip():
        sections.append(f"## Git Diff ({args.mode})\n```diff\n{diff_text}\n```")
    elif skipped:
        sections.append("## Git Diff\n（部分未跟踪文件已跳过，没有可发送的差异。请仅给出本地检查清单。）")
    else:
        sections.append("## Git Diff\n（当前无未提交代码差异，请仅结合计划与评审重点给出检查清单。）")

    review_prompt = run.scoped_prompt("\n\n---\n\n".join(sections) + "\n")
    proc, payload, review_text, code, status, reason, fields = _gemini_process(run, review_prompt)
    if proc is None:
        return run.finish(code, status=status, reason=reason, ok=False, files_reviewed=[], **fields)
    verdict = _review_verdict(review_text)
    if code == 0 and verdict == "unknown":
        code, status, reason = 1, "incomplete", "unknown_review_verdict"
    body = f"## Review Findings\n\n{review_text}"
    if skipped:
        body += f"\n\n## 已跳过的未跟踪文件（{len(skipped)} 个）\n\n"
        body += "Gemini 未评审以下文件的内容，请在本地逐一检查。\n\n"
        for entry in skipped:
            label = json.dumps(entry["path"], ensure_ascii=False).replace("`", r"\u0060")
            body += f"- `{label}`（`{entry['reason']}`）\n"
    report = _model_report(
        "Gemini Cross-Model Code Review", run, code, proc, body, proc.stderr,
        Mode=args.mode, Model=args.model, **{"Interaction ID": payload.get("id")},
    )
    path = run.report(reviews_dir / f"gemini_review_{now_slug()}-{run.attempt_id}.md", report)
    latest = reviews_dir / "latest.md"
    return run.finish(
        code, status=status, reason=reason, child=proc.returncode, report=path, text=review_text,
        action="CHECK_MODEL_OR_EFFORT" if reason == "invalid_model_or_effort" else None,
        interaction=payload.get("id"), promote=(latest, report, args.as_primary) if code == 0 else None,
        review_alias=reviews_dir / "gemini_api_latest.md", ok=code == 0, mode=args.mode, verdict=verdict, review_passed=code == 0 and verdict == "approve",
        diff_chars=len(diff_text), diff_truncated=truncated, files_reviewed=[*files, *untracked_files],
        skipped_untracked_files=skipped, skipped_untracked_count=len(skipped),
        review_path=str(path), latest_path=str(latest), updated_latest=False,
        review_preview=review_text[:600], **fields,
    )

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="/ccg Workflow checkpoint, 3-tier quota router, and Claude/Codex CLI bridge runner."
    )
    parser.add_argument("--version", action="version", version=_version())
    sub = parser.add_subparsers(dest="command", required=True)

    p_config = sub.add_parser("config", help="Show effective runner settings and CLI paths.")
    p_config.add_argument("--json", action="store_true")
    p_config.set_defaults(func=cmd_config)

    p_doc = sub.add_parser("doctor", help="Check Claude Code CLI & Codex CLI binaries, auth, proxy, and optional live ping.")
    p_doc.add_argument("--workdir", default=None)
    p_doc.add_argument("--ping", action="store_true")
    p_doc.set_defaults(func=cmd_doctor)

    p_route = sub.add_parser(
        "route",
        help="Evaluate Claude CLI->Opus->Carbon and Codex->Neon quotas and emit deterministic routing.",
    )
    p_route.add_argument("--workdir", default=None)
    sm_grp = p_route.add_mutually_exclusive_group()
    sm_grp.add_argument("--swarm-models-json", default=None)
    sm_grp.add_argument("--swarm-models-file", default=None)
    p_route.add_argument("--claude-model", default=DEFAULT_CLAUDE_CLI_MODEL)
    p_route.add_argument("--opus-model", default=DEFAULT_OPUS_MODEL)
    p_route.add_argument("--carbon-model", default=DEFAULT_CARBON_MODEL)
    p_route.add_argument("--neon-model", default=DEFAULT_NEON_MODEL)
    p_route.add_argument("--retry-claude", action="store_true")
    p_route.add_argument("--retry-codex", action="store_true")
    p_route.add_argument("--goal", default=None, help="Optional user goal text to screen for CN/IP Claude isolation.")
    p_route.add_argument("--isolate-claude", action="store_true", help="Force Claude Code CLI isolation (Gemini handles CN/IP/SSH).")
    p_route.set_defaults(func=cmd_route)

    p_init = sub.add_parser("init", help="Initialize .ccg/workflow_state.json and .ccg/plan.md.")
    goals = p_init.add_mutually_exclusive_group()
    goals.add_argument("--goal")
    goals.add_argument("--goal-file")
    p_init.add_argument("--role-policy", choices=("required", "optional"), default="optional")
    p_init.add_argument("--lead-model", default=None)
    p_init.add_argument("--workdir", default=None)
    p_init.add_argument("--force", action="store_true")
    p_init.add_argument("--isolate-claude", action="store_true", help="Lock workflow to isolate Claude Code CLI from CN/IP/SSH.")
    p_init.set_defaults(func=cmd_init)

    p_chk = sub.add_parser("checkpoint", help="Update workflow phase, status, subtasks, or notes.")
    p_chk.add_argument("--workdir", default=None)
    p_chk.add_argument("--promote-review")
    p_chk.add_argument("--phase", choices=VALID_PHASES, default=None)
    p_chk.add_argument("--status", choices=VALID_STATUSES, default=None)
    p_chk.add_argument("--lead-model", default=None)
    p_chk.add_argument(
        "--subtask",
        action="append",
        help="Repeatable subtask update formatted as NAME:STATUS[:OWNER[:SUMMARY]]",
    )
    p_chk.add_argument("--note", action="append", help="Repeatable progress note.")
    p_chk.set_defaults(func=cmd_checkpoint)

    p_stat = sub.add_parser("status", help="Show current CCG workflow state if present.")
    p_stat.add_argument("--workdir", default=None)
    p_stat.set_defaults(func=cmd_status)

    p_res = sub.add_parser("resume", help="Switch lead model (optional) and emit resume handoff brief.")
    p_res.add_argument("--workdir", default=None)
    p_res.add_argument("--new-lead-model", default=None)
    p_res.add_argument("--reason", default="quota_or_user_switch")
    p_res.set_defaults(func=cmd_resume)

    p_dec = sub.add_parser(
        "decide",
        help="Record user decisions (from grill-me / ask_question) or mid-run BTW constraints into .ccg/decisions.md.",
    )
    p_dec.add_argument("--workdir", default=None)
    p_dec.add_argument("--decision-id")
    p_dec.add_argument("--confirm-recommended", action="store_true")
    roles = p_dec.add_mutually_exclusive_group()
    roles.add_argument("--roles-file")
    roles.add_argument("--roles-json")
    p_dec.add_argument("--external-gemini", choices=EXTERNAL_GEMINI_POLICIES,
                       help="设置当前工作流允许外部 Gemini 执行的任务范围。")
    ans_grp = p_dec.add_mutually_exclusive_group()
    ans_grp.add_argument("--answer-json", default=None, help="JSON object of user answers.")
    ans_grp.add_argument("--answer-file", default=None, help="Path to JSON file of user answers.")
    p_dec.add_argument("--note", action="append", help="Repeatable constraint or decision note.")
    p_dec.add_argument("--btw", action="store_true", help="Record as a non-blocking mid-run BTW user constraint.")
    p_dec.add_argument("--source", default="user", help="Origin label (default: user).")
    p_dec.set_defaults(func=cmd_decide)

    p_cexec = sub.add_parser(
        "claude-exec",
        help="Run a scoped headless Claude Code CLI task (Lead Architect Tier 1) with exit-42 fallback to Opus/Carbon.",
    )
    p_cexec.add_argument("--task-id", required=True)
    p_cexec.add_argument("--isolate-claude", action="store_true")
    for command in (p_route, p_init, p_cexec):
        command.add_argument("--claude-policy", choices=("off", "on", "redact", "isolate"))
    cprompt_grp = p_cexec.add_mutually_exclusive_group(required=True)
    cprompt_grp.add_argument("--prompt")
    cprompt_grp.add_argument("--prompt-file")
    p_cexec.add_argument("--workdir", default=None)
    p_cexec.add_argument(
        "--add-dir", action="append", metavar="DIR",
        help="Include an additional host directory. Repeat for more directories. Mapped references are read-only.",
    )
    p_cexec.add_argument("--sandbox", choices=("read-only", "workspace-write"), default=None)
    p_cexec.add_argument(
        "--permission-mode",
        choices=("plan", "acceptEdits", "bypassPermissions", "default", "dontAsk", "auto"),
        default=None,
    )
    p_cexec.add_argument("--model")
    p_cexec.add_argument("--role")
    p_cexec.add_argument("--effort")
    p_cexec.add_argument("--resume-session", default=None)
    p_cexec.add_argument("--ephemeral", action="store_true")
    p_cexec.add_argument("--timeout", type=int, default=3600, help="Timeout in seconds (default: 3600; 0 = unlimited).")
    p_cexec.add_argument(
        "--stall-timeout",
        type=int,
        default=DEFAULT_CLAUDE_STALL_TIMEOUT_SECONDS,
        help="Hard stall timeout in seconds when waiting on model stream with no progress (default: 420; 0 = disabled).",
    )
    p_cexec.add_argument(
        "--heartbeat-interval",
        type=int,
        default=DEFAULT_CLAUDE_HEARTBEAT_SECONDS,
        help="Periodic heartbeat progress interval in seconds (default: 30; 0 = disabled).",
    )
    p_cexec.add_argument(
        "--no-partial-messages",
        action="store_true",
        help="Disable --include-partial-messages on Claude Code CLI.",
    )
    csm_grp = p_cexec.add_mutually_exclusive_group()
    csm_grp.add_argument("--swarm-models-json", default=None)
    csm_grp.add_argument("--swarm-models-file", default=None)
    p_cexec.add_argument("--opus-model", default=DEFAULT_OPUS_MODEL)
    p_cexec.add_argument("--carbon-model", default=DEFAULT_CARBON_MODEL)
    p_cexec.add_argument("--simulate-quota-error", action="store_true")
    p_cexec.add_argument("--retry-claude", action="store_true")
    p_cexec.add_argument(
        "--sanitized-consult",
        action="store_true",
        help="Allow a de-identified read-only question. The infrastructure isolation guard scans it when enabled.",
    )
    p_cexec.set_defaults(func=cmd_claude_exec)

    p_exec = sub.add_parser("codex-exec", help="Run a scoped headless Codex task and record session.")
    p_exec.add_argument("--task-id", required=True)
    prompt_grp = p_exec.add_mutually_exclusive_group(required=True)
    prompt_grp.add_argument("--prompt")
    prompt_grp.add_argument("--prompt-file")
    p_exec.add_argument("--workdir", default=None)
    p_exec.add_argument("--sandbox", choices=("read-only", "workspace-write"), default="workspace-write")
    p_exec.add_argument("--model")
    p_exec.add_argument("--role")
    p_exec.add_argument("--effort")
    p_exec.add_argument("--service-tier", choices=("default", "fast"), default="fast")
    p_exec.add_argument("--resume-session", default=None)
    p_exec.add_argument("--ephemeral", action="store_true")
    p_exec.add_argument("--timeout", type=int, default=3600, help="Timeout in seconds (default: 3600; 0 = unlimited).")
    p_exec.add_argument("--neon-model", default=DEFAULT_NEON_MODEL)
    p_exec.add_argument("--simulate-quota-error", action="store_true")
    p_exec.add_argument("--retry-codex", action="store_true")
    p_exec.set_defaults(func=cmd_codex_exec)

    p_rev = sub.add_parser("codex-review", help="Run cross-model code review via Codex.")
    p_rev.add_argument("--workdir", default=None)
    p_rev.add_argument(
        "--mode",
        choices=("uncommitted", "base", "commit", "prompt-only"),
        default="uncommitted",
    )
    p_rev.add_argument("--target", default=None, help="Branch for --mode base or SHA for --mode commit.")
    p_rev.add_argument("--prompt", default=None)
    p_rev.add_argument("--model")
    p_rev.add_argument("--role")
    p_rev.add_argument("--effort")
    p_rev.add_argument("--service-tier", choices=("default", "fast"), default="fast")
    p_rev.add_argument("--timeout", type=int, default=3600, help="Timeout in seconds (default: 3600; 0 = unlimited).")
    p_rev.add_argument("--neon-model", default=DEFAULT_NEON_MODEL)
    p_rev.add_argument("--simulate-quota-error", action="store_true")
    p_rev.add_argument("--retry-codex", action="store_true")
    p_rev.set_defaults(func=cmd_codex_review)

    p_gexec = sub.add_parser(
        "gemini-exec",
        help="Run a read-only offload task via official gemini-api CLI (auto-fallback for gemini-web).",
    )
    p_gexec.add_argument("--task-id", required=True)
    gprompt_grp = p_gexec.add_mutually_exclusive_group(required=True)
    gprompt_grp.add_argument("--prompt")
    gprompt_grp.add_argument("--prompt-file")
    p_gexec.add_argument("--workdir", default=None)
    p_gexec.add_argument("--model")
    p_gexec.add_argument("--role")
    p_gexec.add_argument("-i", "--input", action="append", help="Repeatable local file/image/PDF/URL input.")
    p_gexec.add_argument("--system", default=None)
    p_gexec.add_argument("--resume-interaction", default=None, help="Previous interaction ID for multi-turn continuation.")
    p_gexec.add_argument("--timeout", type=int, default=300)
    p_gexec.set_defaults(func=cmd_gemini_exec)

    p_grev = sub.add_parser(
        "gemini-review",
        help="Run an independent cross-model diff review via official gemini-api CLI.",
    )
    p_grev.add_argument("--workdir", default=None)
    p_grev.add_argument("--mode", choices=("uncommitted", "staged", "base"), default="uncommitted")
    p_grev.add_argument("--target", default=None, help="Base branch/ref for --mode base.")
    p_grev.add_argument("--prompt", default=None, help="Optional extra review focus.")
    p_grev.add_argument("--model")
    p_grev.add_argument("--role")
    p_grev.add_argument("--as-primary", action="store_true", help="Also overwrite .ccg/reviews/latest.md.")
    p_grev.add_argument("--timeout", type=int, default=300)
    p_grev.set_defaults(func=cmd_gemini_review)

    english = sub.add_parser("english", help="Prepare or validate English briefs for Claude.")
    actions = english.add_subparsers(dest="operation", required=True)
    prepare = actions.add_parser("prepare")
    prepare.add_argument("--task-id")
    commit = actions.add_parser("commit")
    inputs = commit.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--input-file", type=Path)
    inputs.add_argument("--input-json")
    for command in (prepare, commit):
        command.add_argument("--workdir")
        command.add_argument("--add-dir", action="append", default=[])
        command.add_argument("--json", action="store_true")
        command.set_defaults(func=cmd_english)

    for command in sub.choices.values():
        command.add_argument("--harness", choices=("auto", *HARNESSES), default="auto")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "isolate_claude", False) and args.claude_policy in ("off", "redact"):
        return _emit(_result(EXIT_CN_POLICY_GEMINI_ONLY, claude_isolation_blocked=True,
                             reason="conflicting_claude_policy", action="CORRECT_ARGUMENTS_AND_RETRY"),
                     EXIT_CN_POLICY_GEMINI_ONLY)
    try:
        return args.func(args)
    except RunnerError as exc:
        details = {**getattr(args, "role_result", {}), **exc.details}
        action = details.pop("action", None)
        return _emit(_result(exc.code, reason=exc.reason, action=action,
                             **{"error": exc.reason, **details}), exc.code)
    except RedactionError as exc:
        return _emit(_result(EXIT_REDACTION_FAILED, reason=exc.reason, action=exc.action,
                             **getattr(args, "role_result", {}), **exc.details), EXIT_REDACTION_FAILED)
    except Exception as exc:
        # Shared role validation errors can also come from decide.
        if hasattr(exc, "to_dict") and hasattr(exc, "exit_code"):
            details = exc.to_dict()
            details.pop("exit_code", None)
            return _emit(_result(exc.exit_code, **details), exc.exit_code)
        print(f"ccg_runner error: {exc}", file=sys.stderr)
        if args.command in ("codex-exec", "codex-review", "claude-exec", "gemini-exec", "gemini-review"):
            return _emit(_result(1, status="failed", reason="runner_error"), 1)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
