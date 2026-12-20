<#
.SYNOPSIS
    Nailong Publisher (Studio) 一键引导安装与启动脚本（Windows）
.DESCRIPTION
    面向 Fork / 克隆仓库后的首次与日常启动：
    1. 自动安装 / 升级 Python 依赖（含最新 yt-dlp>=2026.12.0）
    2. 自动检测 ffmpeg、Node.js、XeLaTeX，缺失时可通过 winget 一键下载安装
    3. 首次运行自动构建前端静态资源（studio/frontend/dist）
    4. 启动本机 Studio 服务（http://127.0.0.1:8000）
.EXAMPLE
    .\studio\start.ps1
    .\studio\start.ps1 -AutoInstall
    .\studio\start.ps1 -Port 8080 -SkipBuild
#>
param(
    [int]$Port = 8000,
    [switch]$AutoInstall,
    [switch]$SkipBuild,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$StudioDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $StudioDir "backend"
$FrontendDir = Join-Path $StudioDir "frontend"

Write-Host ""
Write-Host "=== Nailong Publisher Studio — 环境引导与启动 ===" -ForegroundColor Cyan

# 1. Check Python
$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    Write-Host "[!] 未检测到 Python 3.10+。请先安装 Python (https://www.python.org/downloads/) 后重试。" -ForegroundColor Red
    exit 1
}
Write-Host "[OK] Python: $($PythonCmd.Source)" -ForegroundColor Green

# 2. Install / upgrade Python backend dependencies (including yt-dlp)
Write-Host "[..] 同步后端 Python 依赖与最新 yt-dlp..." -ForegroundColor Yellow
& python -m pip install -q -r (Join-Path $BackendDir "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Host "[!] pip 安装失败，请检查网络或手动执行: python -m pip install -r studio/backend/requirements.txt" -ForegroundColor Red
    exit 1
}
Write-Host "[OK] Python 依赖与 yt-dlp 已就绪" -ForegroundColor Green

# 3. Check native CLI tools & optionally install via winget
$HasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
$RequiredTools = @(
    @{ Name = "ffmpeg";  WingetId = "Gyan.FFmpeg";         Desc = "音视频切片与抽帧" },
    @{ Name = "node";    WingetId = "OpenJS.NodeJS.LTS";   Desc = "YouTube 签名解算与前端构建" },
    @{ Name = "xelatex"; WingetId = "MiKTeX.MiKTeX";       Desc = "出版级中文 PDF 编译（可选但推荐）" }
)

foreach ($tool in $RequiredTools) {
    $found = Get-Command $tool.Name -ErrorAction SilentlyContinue
    if ($found) {
        Write-Host "[OK] $($tool.Name): $($found.Source)" -ForegroundColor Green
        continue
    }
    Write-Host "[!] 未检测到 $($tool.Name)（$($tool.Desc)）" -ForegroundColor Yellow
    if ($HasWinget) {
        $shouldInstall = $AutoInstall.IsPresent
        if (-not $shouldInstall) {
            $ans = Read-Host "是否立即通过 winget 自动下载安装 $($tool.Name) ($($tool.WingetId))? [Y/n]"
            $shouldInstall = ($ans -eq "" -or $ans -match "^[Yy]")
        }
        if ($shouldInstall) {
            Write-Host "[..] 正在安装 $($tool.WingetId)..." -ForegroundColor Cyan
            winget install -e --id $tool.WingetId --accept-package-agreements --accept-source-agreements
            # Refresh current session PATH from machine + user registry
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        }
    } else {
        Write-Host "    请手动安装 $($tool.Name)，或在打开页面后前往「设置 → 环境诊断」查看下载链接。" -ForegroundColor DarkGray
    }
}

# 4. Build frontend once if dist/index.html is missing
$DistIndex = Join-Path $FrontendDir "dist\index.html"
if (-not $SkipBuild -and -not (Test-Path $DistIndex)) {
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        Write-Host "[..] 首次启动：正在安装并构建前端界面..." -ForegroundColor Yellow
        Push-Location $FrontendDir
        try {
            if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
                npm install
            }
            npm run build
        } finally {
            Pop-Location
        }
        Write-Host "[OK] 前端构建完成" -ForegroundColor Green
    } else {
        Write-Host "[!] 未检测到 npm，跳过前端构建（安装 Node.js 后重新运行即可）。" -ForegroundColor Yellow
    }
}

# 5. Start Studio Backend
$Url = "http://127.0.0.1:$Port"
Write-Host ""
Write-Host "[OK] 正在启动 Nailong Publisher Studio -> $Url" -ForegroundColor Green
Write-Host "     首次使用请点击右上角「设置与环境」填入你的 API Key 与自定义站点信息。" -ForegroundColor DarkGray
Write-Host ""

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($TargetUrl)
        Start-Sleep -Seconds 2
        Start-Process $TargetUrl
    } -ArgumentList $Url | Out-Null
}

Set-Location $BackendDir
& python -m uvicorn app.main:app --host 127.0.0.1 --port $Port
