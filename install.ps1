# ARAM 海克斯大亂鬥 LCU 唯讀同步 - 安裝程式（一般使用者權限即可）
# 用法：powershell -ExecutionPolicy Bypass -File .\install.ps1
# 可選參數：-OutputDir <Drive 同步資料夾> -LolDir <LoL 安裝目錄> -PythonPath <python.exe 路徑>
param(
    [string]$OutputDir = "",
    [string]$LolDir = "",
    [string]$PythonPath = ""
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TaskName = "ARAMWarCriminalSync"
$ExpectedRiotId = "Tehsiu#5487"

function Write-Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg) { Write-Host "    [OK] $msg" -ForegroundColor Green }
function Write-Warn2($msg) { Write-Host "    [!] $msg" -ForegroundColor Yellow }

# ---------------------------------------------------------------------------
# 1. 偵測 Python >= 3.10
# ---------------------------------------------------------------------------
Write-Step "偵測 Python（需要 3.10 以上）"
function Test-PythonCandidate($exe, $prefixArgs) {
    try {
        $out = & $exe @prefixArgs -c "import sys; print(sys.executable); print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $lines = @($out)
        $version = [version]$lines[1]
        if ($version -ge [version]"3.10") { return $lines[0] }
    } catch { }
    return $null
}

$pythonExe = $null
if ($PythonPath) {
    $pythonExe = Test-PythonCandidate $PythonPath @()
    if (-not $pythonExe) { Write-Warn2 "指定的 -PythonPath 無法使用或版本太舊，改為自動偵測。" }
}
if (-not $pythonExe) { $pythonExe = Test-PythonCandidate "py" @("-3") }
if (-not $pythonExe) { $pythonExe = Test-PythonCandidate "python" @() }
if (-not $pythonExe) {
    Write-Host @"

找不到 Python 3.10 以上。請先安裝：
  1. 到 https://www.python.org/downloads/ 下載 Python 3.12（或更新版）
  2. 安裝時務必勾選「Add python.exe to PATH」
  3. 裝完後重新執行本安裝程式
"@ -ForegroundColor Red
    exit 1
}
Write-Ok "Python：$pythonExe"
# 排程用 pythonw.exe 隱藏視窗執行（若存在）
$pythonwExe = Join-Path (Split-Path -Parent $pythonExe) "pythonw.exe"
if (-not (Test-Path $pythonwExe)) { $pythonwExe = $pythonExe }

# 輸出資料夾改為程式目錄下的 output（本機暫存，不用 Google Drive）
$syncOutputDir = Join-Path $ScriptDir "output"
New-Item -ItemType Directory -Force -Path (Join-Path $syncOutputDir "matches") | Out-Null
Write-Ok "輸出資料夾：$syncOutputDir"

# ---------------------------------------------------------------------------
# 3. 偵測 LoL 安裝目錄
# ---------------------------------------------------------------------------
Write-Step "偵測 League of Legends 安裝目錄"
$lolInstallDir = $LolDir
if (-not $lolInstallDir) {
    $lolCandidates = @(
        "C:\Riot Games\League of Legends",
        "D:\Riot Games\League of Legends",
        "E:\Riot Games\League of Legends",
        "F:\Riot Games\League of Legends",
        "C:\Program Files\Riot Games\League of Legends",
        "C:\Program Files (x86)\Riot Games\League of Legends"
    )
    foreach ($c in $lolCandidates) {
        if (Test-Path (Join-Path $c "LeagueClientUx.exe")) { $lolInstallDir = $c; break }
    }
}
if ($lolInstallDir) {
    Write-Ok "LoL 目錄：$lolInstallDir"
} else {
    Write-Warn2 "找不到 LoL 安裝目錄，先留空；程式執行時會自動再找常見路徑與客戶端程序。"
    Write-Warn2 "若之後抓不到，請用 -LolDir 參數重新執行安裝並指定實際路徑。"
    $lolInstallDir = ""
}

# ---------------------------------------------------------------------------
# 4. 寫 config.json（重跑安裝會覆寫更新）
# ---------------------------------------------------------------------------
Write-Step "寫入設定檔 config.json"
$config = [ordered]@{
    expected_riot_id = $ExpectedRiotId
    output_dir       = $syncOutputDir
    lol_install_dir  = $lolInstallDir
    lookback_days    = 14
    max_scan_matches = 300
    worker_url       = "https://line-group-gemini-bot.liyocharn.workers.dev"
    worker_key       = ""
}
$configPath = Join-Path $ScriptDir "config.json"
$config | ConvertTo-Json | Set-Content -Path $configPath -Encoding UTF8
Write-Ok "設定檔：$configPath（預期帳號 $ExpectedRiotId）"

# ---------------------------------------------------------------------------
# 5. 註冊工作排程（登入時 + 每 10 分鐘 + 每日 00:25）
# ---------------------------------------------------------------------------
Write-Step "註冊工作排程 $TaskName"
$scriptPath = Join-Path $ScriptDir "aram_sync.py"
$action = New-ScheduledTaskAction -Execute $pythonwExe `
    -Argument "`"$scriptPath`"" -WorkingDirectory $ScriptDir

$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$triggerDaily = New-ScheduledTaskTrigger -Daily -At "00:25"
# 每 10 分鐘重複：以一次觸發 + 重複間隔實現（重複 10 年等同長期）
$triggerRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 10) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName `
    -Action $action `
    -Trigger @($triggerLogon, $triggerDaily, $triggerRepeat) `
    -Settings $settings `
    -Description "ARAM 海克斯大亂鬥 LCU 唯讀同步：每 10 分鐘把已結束對局上傳到 Cloudflare Worker，供戰犯榜分析。" `
    -Force | Out-Null
Write-Ok "排程已註冊（登入時、每 10 分鐘、每日 00:25；錯過會補跑）"

# ---------------------------------------------------------------------------
# 6. 立即測試：--probe + 一次同步
# ---------------------------------------------------------------------------
Write-Step "立即測試（唯讀診斷 + 一次同步）"
Write-Host "    若 LoL 客戶端尚未開啟，請現在開啟並登入 $ExpectedRiotId，測試才抓得到對局。"
& $pythonExe $scriptPath --probe
$probeExit = $LASTEXITCODE
& $pythonExe $scriptPath
$syncExit = $LASTEXITCODE

Write-Host "`n================ 安裝結果 ================" -ForegroundColor Cyan
Write-Host "輸出資料夾：$syncOutputDir"
Write-Host "對局 JSON ：$syncOutputDir\matches\match-<gameId>.json"
Write-Host "心跳檔    ：$syncOutputDir\heartbeat.json"
if ($probeExit -eq 0 -and $syncExit -eq 0) {
    Write-Host "測試成功。之後每 10 分鐘自動同步，不需再手動操作。" -ForegroundColor Green
    Write-Host "最後一步：打開 config.json 改 expected_riot_id、worker_url、worker_key"
    Write-Host "助理會設定每日 00:30 戰犯分析排程。"
} else {
    Write-Host "測試未完全成功（probe=$probeExit, sync=$syncExit）。常見原因與下一步：" -ForegroundColor Yellow
    Write-Host "  1. LoL 客戶端未開啟或未登入 -> 開啟並登入後，排程會在 10 分鐘內自動補抓；"
    Write-Host "     也可手動執行：& `"$pythonExe`" `"$scriptPath`" --probe"
    Write-Host "  2. 登入帳號不是 $ExpectedRiotId -> 換帳號登入，或修改 config.json 的 expected_riot_id"
    Write-Host "  診斷報告（已去敏）可貼給助理看：$syncOutputDir\probe-report.json"
}
