# ARAM 海克斯大亂鬥 LCU 唯讀同步 - 移除程式
# 用法：powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
# 預設只移除排程，保留資料與設定；加 -RemoveData / -RemoveConfig 才刪除。
param(
    [switch]$RemoveData,
    [switch]$RemoveConfig,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TaskName = "ARAMWarCriminalSync"

# 1. 移除工作排程
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "[OK] 已移除工作排程 $TaskName" -ForegroundColor Green
} else {
    Write-Host "[!] 找不到工作排程 $TaskName（可能已移除）" -ForegroundColor Yellow
}

# 讀設定取得輸出資料夾位置
$outputDir = $null
$configPath = Join-Path $ScriptDir "config.json"
if (Test-Path $configPath) {
    try {
        $config = Get-Content $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $outputDir = $config.output_dir
    } catch { }
}

# 2. 是否刪除同步資料（預設保留）
$deleteData = $RemoveData
if (-not $Force -and -not $RemoveData -and $outputDir) {
    $answer = Read-Host "是否刪除 Drive 中的同步資料（$outputDir）？[y/N]"
    $deleteData = ($answer -match '^[yY]')
}
if ($deleteData -and $outputDir) {
    # 安全檢查：只刪名為 ARAMWarCriminalSync 的專屬資料夾
    if ((Split-Path -Leaf $outputDir) -eq "ARAMWarCriminalSync" -and (Test-Path $outputDir)) {
        Remove-Item -Recurse -Force $outputDir
        Write-Host "[OK] 已刪除同步資料夾 $outputDir" -ForegroundColor Green
    } else {
        Write-Host "[!] 輸出路徑不是專屬資料夾，為安全起見不自動刪除：$outputDir" -ForegroundColor Yellow
    }
} elseif ($outputDir) {
    Write-Host "保留同步資料：$outputDir"
}

# 3. 是否刪除本機設定與狀態（預設保留）
$deleteConfig = $RemoveConfig
if (-not $Force -and -not $RemoveConfig) {
    $answer = Read-Host "是否刪除本機設定與狀態（config.json、state.db、sync.log）？[y/N]"
    $deleteConfig = ($answer -match '^[yY]')
}
if ($deleteConfig) {
    foreach ($name in @("config.json", "state.db", "sync.log", "sync.log.1")) {
        $path = Join-Path $ScriptDir $name
        if (Test-Path $path) { Remove-Item -Force $path }
    }
    Write-Host "[OK] 已刪除本機設定與狀態" -ForegroundColor Green
} else {
    Write-Host "保留本機設定與狀態於：$ScriptDir"
}

Write-Host "`n移除完成。程式檔案本身仍在 $ScriptDir，不需要時可直接刪除整個資料夾。"
Write-Host "提醒：Muse 端的每日 00:30 分析排程需另外在聊天中請助理停止。"
