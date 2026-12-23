# 景区智搜 · 一键启动演示环境
# 用法：  powershell -ExecutionPolicy Bypass -File .\start-demo.ps1
#         powershell -ExecutionPolicy Bypass -File .\start-demo.ps1 -NoBrowser
# 停止：  powershell -ExecutionPolicy Bypass -File .\stop-demo.ps1

param(
    [switch]$NoBrowser,
    [switch]$SkipPreflight
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendDir = Join-Path $root 'backend'
$frontendDir = Join-Path $root 'frontend'
$python = Join-Path $root '.venv\Scripts\python.exe'
$stateFile = Join-Path $root '.demo-state.json'
$BACKEND_PORT = 8765
$FRONTEND_PORT = 5174
$TTS_PORT = 8770

# 某些受限会话 / 精简 Windows 环境里用户的 %TEMP% 对子进程不可写。把本次启动的
# Python（含 FastAPI 上传临时文件）和 npm 子进程的临时目录放到工作区内的固定目录，
# 不修改系统环境，也避免上传录音时 SpooledTemporaryFile 找不到可用目录。
$runtimeTemp = Join-Path $root '.runtime-temp'
New-Item -ItemType Directory -Force -Path $runtimeTemp | Out-Null
$env:TEMP = $runtimeTemp
$env:TMP = $runtimeTemp

function Write-Step($text) { Write-Host "== $text" -ForegroundColor Cyan }
function Write-Ok($text) { Write-Host "   [OK] $text" -ForegroundColor Green }
function Write-Warn2($text) { Write-Host "   [!!] $text" -ForegroundColor Yellow }

function Test-Listening([int]$port) {
    $conns = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    return [bool]$conns
}

function Wait-Http([string]$url, [int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -ge 200 -and $r.StatusCode -lt 500) { return $true }
        } catch {
            if ($_.Exception.Response -and $_.Exception.Response.StatusCode.value__ -lt 500) { return $true }
        }
        Start-Sleep -Milliseconds 800
        Write-Host '.' -NoNewline
    }
    Write-Host ''
    return $false
}

# ---------- 0. 环境自检 ----------
Write-Step '0/4 检查目录与解释器'
foreach ($p in @($backendDir, $frontendDir)) {
    if (-not (Test-Path $p)) { throw "缺少目录：$p" }
}
if (-not (Test-Path $python)) { throw "缺少后端虚拟环境：$python（先按 README 建 venv 并装 requirements.txt）" }
Write-Ok "后端目录 $backendDir"
Write-Ok "前端目录 $frontendDir"
Write-Ok "Python $python"

$state = @{ startedByUs = @(); backendPid = $null; frontendPid = $null; localTtsPid = $null }

# ---------- 1. 后端 ----------
Write-Step "1/4 后端 API（:$BACKEND_PORT）"
if (Test-Listening $BACKEND_PORT) {
    Write-Warn2 "端口 $BACKEND_PORT 已在监听，复用现有进程（不会重复启动）"
} else {
    $db = Join-Path $backendDir 'data\xiaojuan.db'
    if (-not (Test-Path $db)) {
        Write-Warn2 '未找到 data\xiaojuan.db，首次运行需要导入示范景区资料（约 1-2 分钟）'
        Push-Location $backendDir
        try { & $python 'scripts\seed.py' } finally { Pop-Location }
    }
    $proc = Start-Process -FilePath $python `
        -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$BACKEND_PORT") `
        -WorkingDirectory $backendDir -WindowStyle Minimized -PassThru
    $state.backendPid = $proc.Id
    $state.startedByUs += 'backend'
    Write-Host '   等待 /health ' -NoNewline
    if (-not (Wait-Http "http://127.0.0.1:$BACKEND_PORT/health" 90)) {
        Write-Warn2 '后端 90 秒内没起来，看后端窗口的报错'
    } else { Write-Host ''; Write-Ok '后端已就绪' }
}

if (-not $SkipPreflight) {
    Write-Step '   大模型状态'
    Push-Location $backendDir
    try {
        & $python 'scripts\check_llm.py' '--status' 2>&1 | ForEach-Object { Write-Host "   $_" }
    } catch {
        Write-Warn2 "check_llm 执行失败：$($_.Exception.Message)"
    } finally { Pop-Location }
}

# ---------- 1.5 本机开源声音引擎（WSL: F5-TTS v1 Base） ----------
Write-Step "1.5/4 本机开源声音引擎（:$TTS_PORT）"
if (Test-Listening $TTS_PORT) {
    Write-Warn2 "端口 $TTS_PORT 已在监听，复用现有本机声音引擎"
} else {
    try {
        $ttsDrive = $backendDir.Substring(0, 1).ToLower()
        $ttsRest = $backendDir.Substring(2) -replace '\\', '/'
        $ttsBackendWsl = "/mnt/$ttsDrive$ttsRest"
        $ttsScriptWsl = "$ttsBackendWsl/scripts/local_tts_wsl.sh"
        # 让 wsl.exe 进程在前台托管 worker：WSL 空闲时不会把这个有 GPU 的进程回收掉。
        $ttsProc = Start-Process -FilePath 'wsl.exe' `
            -ArgumentList @('-d', 'Ubuntu', '--', 'bash', $ttsScriptWsl, 'run') `
            -WindowStyle Hidden -PassThru
        $state.localTtsPid = $ttsProc.Id
        $state.startedByUs += 'localtts'
        Write-Host "   已启动本机声音引擎（wsl 进程 $($ttsProc.Id)）"
        Write-Host '   等待 F5-TTS 加载 ' -NoNewline
        $deadline = (Get-Date).AddSeconds(120)
        $ttsReady = $false
        while ((Get-Date) -lt $deadline) {
            try {
                $health = Invoke-RestMethod -Uri "http://127.0.0.1:$TTS_PORT/health" -TimeoutSec 2
                if ($health.loaded) { $ttsReady = $true; break }
            } catch { }
            Start-Sleep -Milliseconds 800
            Write-Host '.' -NoNewline
        }
        Write-Host ''
        if ($ttsReady) { Write-Ok '本机开源声音引擎已就绪' }
        else { Write-Warn2 '本机开源声音引擎暂时没加载好；稍后到后台「声音库」刷新状态' }
    } catch {
        Write-Warn2 "启动本机声音引擎失败：$($_.Exception.Message)"
    }
}

# ---------- 2. 前端 ----------
Write-Step "2/4 前端 H5（:$FRONTEND_PORT）"
if (Test-Listening $FRONTEND_PORT) {
    Write-Warn2 "端口 $FRONTEND_PORT 已在监听，复用现有进程"
} else {
    $npm = (Get-Command npm.cmd -ErrorAction SilentlyContinue)
    if (-not $npm) { throw '找不到 npm.cmd，请把 Node.js 加进 PATH' }
    $proc = Start-Process -FilePath $npm.Source -ArgumentList @('run', 'dev') `
        -WorkingDirectory $frontendDir -WindowStyle Minimized -PassThru
    $state.frontendPid = $proc.Id
    $state.startedByUs += 'frontend'
    Write-Host '   等待页面 ' -NoNewline
    if (-not (Wait-Http "http://127.0.0.1:$FRONTEND_PORT/" 120)) {
        Write-Warn2 '前端 120 秒内没起来，看前端窗口的报错'
    } else { Write-Host ''; Write-Ok '前端已就绪' }
}

$state | ConvertTo-Json | Set-Content -Path $stateFile -Encoding UTF8

# ---------- 3. 演示入口 ----------
$F = "http://127.0.0.1:$FRONTEND_PORT"
$B = "http://127.0.0.1:$BACKEND_PORT"
Write-Host ''
Write-Host '============================================================' -ForegroundColor DarkGray
Write-Host '  景区智搜 · 演示环境已就绪' -ForegroundColor White
Write-Host '============================================================' -ForegroundColor DarkGray
Write-Host ("  入口选择页      {0}/" -f $F) -ForegroundColor Green
Write-Host ("  游客端 欢迎页   {0}/visitor/welcome" -f $F) -ForegroundColor Green
Write-Host ("  游客端 对话     {0}/visitor/chat" -f $F)
Write-Host ("  游客端 路线     {0}/visitor/route" -f $F)
Write-Host ("  游客端 定位     {0}/visitor/locate" -f $F)
Write-Host ("  管理后台        {0}/admin/login   账号 admin / admin" -f $F)
Write-Host ("  接口文档        {0}/docs" -f $B)
Write-Host '------------------------------------------------------------' -ForegroundColor DarkGray
Write-Host '  提示：' -ForegroundColor DarkGray
Write-Host '   · 对话页若回答像原文摘录，说明还没配大模型密钥（去后台「模型设置」填）' -ForegroundColor DarkGray
Write-Host '   · XMOV 3D / 豆包声线：登录后台 →「数字人」页配置（不再单开游客端联调台）' -ForegroundColor DarkGray
Write-Host '   · 停止：双击根目录的 停止演示.bat（或运行 stop-demo.ps1）' -ForegroundColor DarkGray
Write-Host '============================================================' -ForegroundColor DarkGray

if (-not $NoBrowser) {
    Start-Process "$F/" | Out-Null
}
