# Windows 本地部署 `daily_stock_analysis` × Core 1.2 × Antigravity 协同指南

本指南帮助你在 **Windows 电脑** 上 5 分钟落地完整闭环：
- **本地浏览器 Web 工作台（`http://127.0.0.1:8000`）**：完整 10 页 React 界面（首页决策仪表盘、智能选股页 Core 1.2、持仓、回测、告警）；
- **本地 Core 1.2 全市场选股引擎**：不消耗大模型 Token，快速完成全市场 5,500+ A 股的 2+5 硬筛选；
- **Antigravity 本地协同（MCP + 工作区 Skill）**：由 Antigravity 担任免费的 AI 策略顾问与实时情报员，负责 **Agent 策略问股** 与 **实时新闻 / 公告 / 财报 / 舆情核查**，并一键把最终决策仪表盘回写进本地 DSA 网页！

---

## 一、前提环境（Windows）

1. **Git**：[git-scm.com](https://git-scm.com/download/win)
2. **Python 3.11 或 3.12**：[python.org](https://www.python.org/downloads/)（安装时勾选 `Add python.exe to PATH`）
3. **Node.js 20+ LTS**：[nodejs.org](https://nodejs.org/)（用于编译 `apps/dsa-web` 前端）
4. **Antigravity 桌面版 / IDE**

> **提示**：Windows 建议克隆到短路径（如 `C:\dsa`），避免路径过长报错。

---

## 二、3 步完成本地安装与启动

打开 **PowerShell**（推荐普通用户权限即可）：

### 第 1 步：克隆你的个人 Fork 并切到 Core 1.2 分支（合并 PR #1 后可直接用 `main`）
```powershell
git clone https://github.com/micofuture-tech/daily_stock_analysis.git C:\dsa
cd C:\dsa
git checkout feat/core12-screener
```

### 第 2 步：运行一键安装脚本（自动装依赖、编译前端、配置 `.env` 并注册 Antigravity MCP）
```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows_antigravity.ps1 -RegisterMcp
```
脚本会自动完成：
- 创建 `.venv` 虚拟环境并安装 WebUI、Core 1.2 与 `mcp` 依赖（默认跳过 Windows 易编译失败的 `TA-Lib`）；
- 编译 `apps/dsa-web` 到 `static/`；
- 生成 `.env`（默认开启 `SCREENING_ENABLED=true`、`ADMIN_AUTH_ENABLED=false`、`AGENT_MODE=true`）；
- 备份并自动把 `dsa-local` MCP 服务写入 `%USERPROFILE%\.gemini\config\mcp_config.json`（参考模板见 `docs/examples/antigravity_mcp_config.windows.json`）。

### 第 3 步：双击启动本地 Web 工作台
直接双击根目录的 **`start_windows_dsa.bat`**，等待 4 秒会自动打开浏览器：
- 首页工作台：`http://127.0.0.1:8000`
- 智能选股页：`http://127.0.0.1:8000/screening`（选择 **`Core 1.2 体系化选股`** 点击“开始选股”）
- 策略问股页：`http://127.0.0.1:8000/chat`（如需在网页内直接聊天，在 `/settings` 填入 DeepSeek / Gemini API Key 即可；若全部交由 Antigravity 协同，则无需填写任何付费 Key！）

---

## 三、日常如何协同 Antigravity 做“策略问股 + 实时新闻/财报/舆情研判”

1. 用 **Antigravity 桌面版 / IDE** 打开本地目录 **`C:\dsa`**（如刚执行完 `-RegisterMcp`，重启一次 Antigravity 让 `dsa-local` MCP 生效）；
2. Antigravity 会自动发现仓库内的专属技能 **`.agents/skills/core12-dsa-copilot/SKILL.md`** 和策略 **`strategies/core_1_2.yaml`**；
3. 每天 15:05 收盘后，直接在 Antigravity 对话框里说以下任意一句即可：
   - **每日全市场筛选 + 实时情报核查**：
     > “按 core12-dsa-copilot 流程，跑一遍今日 Core 1.2 全市场选股，对通过 2+5 的前 8 只候选股联网核查近 30 天实时新闻、公告（减持/解禁/问询）、业绩预期与行业舆情，并把完整结果回写到本地 DSA 决策仪表盘。”
   - **针对单只股做 Core 1.2 Agent 策略问股**：
     > “调用 dsa-local MCP 查看 002032 的行情、指标和 `dsa://strategies/core_1_2` 规则，结合最新财报和新闻，帮我做一次完整的 Core 1.2 反方证伪与仓位风控推演。”
   - **回写后查看可视化界面**：
     Antigravity 执行 `scripts/writeback_core12_intel.py` 回写后，刷新本地浏览器 `http://127.0.0.1:8000`，即可在 DSA 首页看到带有**实时新闻、业绩预期、利好催化、风险警报、狙击点位与检查清单**的完整决策仪表盘！

---

## 四、常见问题排查

- **PowerShell 报错“无法加载文件，因为在此系统上禁止运行脚本”**：使用命令里附带的 `-ExecutionPolicy Bypass` 参数即可。
- **想在网页内 `/chat` 或“一键深度分析”里直接用外部模型**：访问 `http://127.0.0.1:8000/settings` 配置 `DEEPSEEK_API_KEY` 或 `GEMINI_API_KEY`，以及可选的 `TAVILY_API_KEY` / `BOCHA_API_KEYS`。
- **更新代码**：合并 PR #1 后，在 `C:\dsa` 运行 `git checkout main && git pull`，再次运行 `setup_windows_antigravity.ps1` 即可。
