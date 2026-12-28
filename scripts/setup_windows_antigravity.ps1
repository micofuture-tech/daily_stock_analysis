#Requires -Version 5.1
<#
.SYNOPSIS
    One-click Windows setup for daily_stock_analysis (Core 1.2 + WebUI + Antigravity MCP Copilot).

.DESCRIPTION
    1. Creates local Python venv (.venv) and installs WebUI + Core 1.2 + MCP dependencies
       (avoiding heavy Windows C-extension wheels like TA-Lib by default).
    2. Builds the React WebUI (apps/dsa-web -> static/).
    3. Initializes local .env with SCREENING_ENABLED=true and AGENT_MODE=true.
    4. Generates an Antigravity MCP config file with exact Windows paths and optionally
       merges it into %USERPROFILE%\.gemini\config\mcp_config.json (-RegisterMcp).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\setup_windows_antigravity.ps1 -RegisterMcp
#>

param(
    [switch]$RegisterMcp,
    [switch]$SkipFrontend,
    [switch]$FullRequirements
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  daily_stock_analysis x Core 1.2 (Windows + Antigravity)" -ForegroundColor Cyan
Write-Host "  Repo: $RepoRoot" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

if ($RepoRoot.Length -gt 45) {
    Write-Warning "Current path length ($($RepoRoot.Length)) is fairly long; on Windows a short path like C:\dsa is recommended."
}

# 1. Check Python
$PythonCmd = $null
foreach ($candidate in @("python", "py")) {
    if (Get-Command $candidate -ErrorAction SilentlyContinue) {
        $PythonCmd = $candidate
        break
    }
}
if (-not $PythonCmd) {
    throw "Python 3.10+ not found on PATH. Please install Python 3.12 from https://www.python.org/downloads/ and check 'Add python.exe to PATH'."
}
& $PythonCmd --version

# 2. Create venv
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "`n[1/5] Creating Python virtual environment (.venv)..." -ForegroundColor Green
    if ($PythonCmd -eq "py") {
        & py -3 -m venv $VenvDir
    } else {
        & python -m venv $VenvDir
    }
} else {
    Write-Host "`n[1/5] Reusing existing virtual environment (.venv)" -ForegroundColor Green
}

# 3. Install Python dependencies
Write-Host "`n[2/5] Installing Python dependencies (WebUI + Core 1.2 + MCP)..." -ForegroundColor Green
& $VenvPython -m pip install --upgrade pip --quiet

if ($FullRequirements) {
    & $VenvPython -m pip install -r (Join-Path $RepoRoot "requirements.txt") "mcp>=1.0.0,<2"
} else {
    $CorePkgs = @(
        "python-dotenv>=1.0.0",
        "sqlalchemy>=2.0.0",
        "pyyaml>=6.0",
        "jinja2>=3.1.0",
        "tenacity>=8.2.0",
        "json-repair>=0.55.1",
        "httpx[socks]",
        "requests>=2.31.0",
        "pandas>=2.0.0",
        "numpy>=1.24.0",
        "markdown2>=2.4.0",
        "schedule>=1.2.0",
        "pypinyin>=0.50.0",
        "openpyxl>=3.1.0",
        "fake-useragent>=1.4.0",
        "newspaper3k>=0.2.8",
        "lxml_html_clean",
        "fastapi>=0.109.0",
        "uvicorn[standard]>=0.27.0",
        "python-multipart>=0.0.6",
        "mcp>=1.0.0,<2"
    )
    & $VenvPython -m pip install @CorePkgs
}

# 4. Build React WebUI
if (-not $SkipFrontend) {
    Write-Host "`n[3/5] Building DSA React WebUI (apps/dsa-web -> static/)..." -ForegroundColor Green
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        throw "Node.js / npm not found. Please install Node.js 20+ LTS from https://nodejs.org/ and rerun."
    }
    Push-Location (Join-Path $RepoRoot "apps\dsa-web")
    try {
        try {
            & npm ci --registry=https://registry.npmmirror.com --no-audit --no-fund
        } catch {
            Write-Warning "npm ci via npmmirror failed; retrying with npmjs registry..."
            & npm install --registry=https://registry.npmjs.org --no-audit --no-fund
        }
        & npm run build
    } finally {
        Pop-Location
    }
} else {
    Write-Host "`n[3/5] Skipping frontend build (-SkipFrontend)" -ForegroundColor Yellow
}

# 5. Initialize .env if absent
Write-Host "`n[4/5] Checking local .env configuration..." -ForegroundColor Green
$EnvPath = Join-Path $RepoRoot ".env"
if (-not (Test-Path $EnvPath)) {
    @"
# Local Windows configuration for daily_stock_analysis x Core 1.2
SCREENING_ENABLED=true
ADMIN_AUTH_ENABLED=false
AGENT_MODE=true
STOCK_LIST=002032,601398,000651,300073,603257
# Optional: configure an LLM API key if you also want in-browser /chat & auto LLM runs
# DEEPSEEK_API_KEY=
# GEMINI_API_KEY=
"@ | Set-Content -Path $EnvPath -Encoding UTF8
    Write-Host "  Created .env with SCREENING_ENABLED=true, ADMIN_AUTH_ENABLED=false"
} else {
    Write-Host "  Existing .env preserved (verify SCREENING_ENABLED=true inside .env)"
}

# 6. Generate Antigravity MCP config with exact Windows paths
Write-Host "`n[5/5] Generating Antigravity MCP configuration..." -ForegroundColor Green
$DbPath = Join-Path $RepoRoot "data\stock_analysis.db"
$McpServerDef = [ordered]@{
    command = $VenvPython
    args    = @("-m", "src.mcp_server")
    env     = [ordered]@{
        PYTHONPATH        = $RepoRoot
        PYTHONUTF8        = "1"
        SCREENING_ENABLED = "true"
        DATABASE_PATH     = $DbPath
    }
}
$LocalMcpWrapper = [ordered]@{
    mcpServers = [ordered]@{
        "dsa-local" = $McpServerDef
    }
}
$LocalMcpOut = Join-Path $RepoRoot "data\antigravity_mcp_config.local.json"
New-Item -ItemType Directory -Force -Path (Split-Path $LocalMcpOut) | Out-Null
$LocalMcpWrapper | ConvertTo-Json -Depth 6 | Set-Content -Path $LocalMcpOut -Encoding UTF8
Write-Host "  Generated: $LocalMcpOut"

if ($RegisterMcp) {
    $GlobalMcpDir = Join-Path $env:USERPROFILE ".gemini\config"
    $GlobalMcpFile = Join-Path $GlobalMcpDir "mcp_config.json"
    New-Item -ItemType Directory -Force -Path $GlobalMcpDir | Out-Null

    $ConfigObj = @{ mcpServers = @{} }
    if (Test-Path $GlobalMcpFile) {
        $BackupFile = "$GlobalMcpFile.bak.$(Get-Date -Format 'yyyyMMddHHmmss')"
        Copy-Item $GlobalMcpFile $BackupFile -Force
        Write-Host "  Backed up existing MCP config to: $BackupFile"
        try {
            $Parsed = Get-Content $GlobalMcpFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $ServersHash = @{}
            if ($null -ne $Parsed.mcpServers) {
                $Parsed.mcpServers.PSObject.Properties | ForEach-Object {
                    $ServersHash[$_.Name] = $_.Value
                }
            }
            $ConfigObj = @{ mcpServers = $ServersHash }
        } catch {
            Write-Warning "Could not parse existing mcp_config.json; creating fresh structure (backup preserved)."
        }
    }
    $ConfigObj.mcpServers["dsa-local"] = $McpServerDef
    $ConfigObj | ConvertTo-Json -Depth 8 | Set-Content -Path $GlobalMcpFile -Encoding UTF8
    Write-Host "  Registered 'dsa-local' MCP server in: $GlobalMcpFile" -ForegroundColor Cyan
} else {
    Write-Host "  Tip: rerun with -RegisterMcp to auto-register into %USERPROFILE%\.gemini\config\mcp_config.json" -ForegroundColor Yellow
}

Write-Host "`nSetup complete! Double-click 'start_windows_dsa.bat' to launch http://127.0.0.1:8000" -ForegroundColor Cyan
