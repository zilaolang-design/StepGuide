# ------------------------------------------------------------
#  StepGuide 步骤宝 安装脚本（PowerShell，UTF-8 BOM）
#  免管理员权限：装到当前用户 %LOCALAPPDATA%\StepGuide
#  由 安装.bat（ASCII 引导）调用
# ------------------------------------------------------------
$ErrorActionPreference = "Stop"
$APPVER = "v2.13"

$stage  = $PSScriptRoot
$src    = Join-Path $stage "StepGuide"
$srcExe = Join-Path $src "StepGuide.exe"

function Pause-Exit($code) {
    Write-Host ""
    Read-Host "按回车键退出"
    exit $code
}

Write-Host ""
Write-Host "============================================"
Write-Host "  StepGuide 步骤宝 - 安装  $APPVER"
Write-Host "============================================"

# ---- 0. 检查安装文件是否完整（查**源**目录，不是目标目录！）----
if (-not (Test-Path $srcExe)) {
    Write-Host "[错误] 没找到 StepGuide\StepGuide.exe。" -ForegroundColor Red
    Write-Host ""
    Write-Host "       解压后的目录应该是这样：" -ForegroundColor Yellow
    Write-Host "         <解压目录>\安装.bat" -ForegroundColor Yellow
    Write-Host "         <解压目录>\install.ps1" -ForegroundColor Yellow
    Write-Host "         <解压目录>\安装说明.txt" -ForegroundColor Yellow
    Write-Host "         <解压目录>\StepGuide\StepGuide.exe" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "       当前脚本位置：$stage" -ForegroundColor Yellow
    Write-Host "       请把整个文件夹一起解压后，再双击里面的 安装.bat。" -ForegroundColor Yellow
    Pause-Exit 1
}

# ---- 1. 决定装给谁 ----
# 正常情况下就是当前用户。以管理员身份运行时（很多人习惯右键"以管理员身份运行"），
# LOCALAPPDATA 可能指到管理员账户下，装完在自己桌面上反而找不到图标——这里纠正回来。
$isAdmin = $false
try {
    $isAdmin = ([Security.Principal.WindowsPrincipal] `
        [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
} catch { }

$localAppData = $env:LOCALAPPDATA
$desktopDir = [Environment]::GetFolderPath("Desktop")
$startDir = Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs"

if ($isAdmin) {
    Write-Host "[提示] 正在以管理员身份运行。" -ForegroundColor Yellow
    Write-Host "       本软件不需要管理员权限，平时直接双击 安装.bat 就行。" -ForegroundColor Yellow
    $owner = ""
    try { $owner = (Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).UserName } catch { }
    if ($owner) { $owner = $owner.Split("\")[-1] }
    if ($owner -and ($owner -ne $env:USERNAME)) {
        $prof = Join-Path $env:SystemDrive ("Users\" + $owner)
        if (Test-Path $prof) {
            $cand = Join-Path $prof "AppData\Local"
            if (Test-Path $cand) { $localAppData = $cand }
            $cand = Join-Path $prof "Desktop"
            if (Test-Path $cand) { $desktopDir = $cand }
            $cand = Join-Path $prof "AppData\Roaming\Microsoft\Windows\Start Menu\Programs"
            if (Test-Path $cand) { $startDir = $cand }
            Write-Host "       已改回登录用户 $owner 的目录安装。"
        }
    }
}
if (-not $localAppData) { $localAppData = Join-Path $env:USERPROFILE "AppData\Local" }

$dest = Join-Path $localAppData "StepGuide"
$exe = Join-Path $dest "StepGuide.exe"
$icon = Join-Path $dest "_internal\app\ui\stepguide.ico"

# 双保险：目标目录必须是 ...\StepGuide，避免把别的东西当成安装目录
if (-not $dest.EndsWith("StepGuide")) {
    Write-Host "[错误] 安装目录异常：$dest" -ForegroundColor Red
    Pause-Exit 1
}

Write-Host ""
Write-Host "  安装位置: $dest"
Write-Host "  源文件  : $src"
Write-Host ""

# ---- 2. 关闭正在运行的实例 ----
$proc = Get-Process StepGuide -ErrorAction SilentlyContinue
if ($proc) {
    Write-Host "[1/4] 关闭正在运行的 StepGuide..."
    $proc | Stop-Process -Force
    Start-Sleep -Seconds 2
} else {
    Write-Host "[1/4] 没有正在运行的实例，跳过"
}

# ---- 3. 复制程序文件（/MIR：同时清掉旧版本残留，避免新老文件混在一起）----
if (-not (Test-Path $dest)) {
    New-Item -ItemType Directory -Path $dest -Force | Out-Null
}
Write-Host "[2/4] 复制程序文件（约 300MB，请稍候）..."
robocopy $src $dest /MIR /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) {
    Write-Host "[错误] 复制失败（代码 $LASTEXITCODE）。" -ForegroundColor Red
    Write-Host "       常见原因：磁盘空间不足、杀毒软件拦截、程序仍在运行。" -ForegroundColor Yellow
    Pause-Exit 1
}
if (-not (Test-Path $exe)) {
    Write-Host "[错误] 复制完成但找不到 StepGuide.exe，安装未成功。" -ForegroundColor Red
    Pause-Exit 1
}

# ---- 4. 快捷方式：桌面 + 开始菜单 ----
Write-Host "[3/4] 创建快捷方式（桌面 + 开始菜单）..."
$made = 0
try {
    $ws = New-Object -ComObject WScript.Shell
    foreach ($dir in @($desktopDir, $startDir)) {
        if (-not $dir -or -not (Test-Path $dir)) { continue }
        $lnk = $ws.CreateShortcut((Join-Path $dir "StepGuide 步骤宝.lnk"))
        $lnk.TargetPath = $exe
        $lnk.WorkingDirectory = $dest
        if (Test-Path $icon) { $lnk.IconLocation = $icon }
        $lnk.Description = "StepGuide 步骤宝 - 操作教程制作"
        $lnk.Save()
        $made++
    }
} catch {
    Write-Host "[提示] 创建快捷方式失败：$($_.Exception.Message)" -ForegroundColor Yellow
}
if ($made -eq 0) {
    Write-Host "[提示] 没能创建快捷方式，可以直接运行：$exe" -ForegroundColor Yellow
}

# ---- 5. 卸载脚本（把这次的真实路径写进去，不再依赖运行时的环境变量）----
Write-Host "[4/4] 生成卸载脚本..."
$unLines = @(
    '# 卸载 StepGuide（教程数据 ~/.stepguide 不会被删除）',
    ('$dest = "' + $dest + '"'),
    'Get-Process StepGuide -ErrorAction SilentlyContinue | Stop-Process -Force',
    'Start-Sleep -Seconds 1',
    '$ws = New-Object -ComObject WScript.Shell',
    ('foreach ($dir in @("' + $desktopDir + '", "' + $startDir + '")) {'),
    '    if (-not $dir -or -not (Test-Path $dir)) { continue }',
    '    $p = Join-Path $dir "StepGuide 步骤宝.lnk"',
    '    if (Test-Path $p) { Remove-Item $p -Force }',
    '}',
    'if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }',
    'Write-Host "卸载完成。你的教程数据仍保存在 ~/.stepguide。"',
    'Read-Host "按回车键退出"'
)
$uninst = ($unLines -join "`r`n")
$uninstPath = Join-Path $dest "uninstall.ps1"
[System.IO.File]::WriteAllText($uninstPath, $uninst,
    (New-Object System.Text.UTF8Encoding $true))
$unbat = "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%uninstPath%`"`r`n"
[System.IO.File]::WriteAllText((Join-Path $dest "卸载StepGuide.bat"), $unbat,
    [System.Text.Encoding]::ASCII)

Write-Host ""
Write-Host "============================================"
Write-Host "  安装完成！  $APPVER"
Write-Host "  桌面已出现「StepGuide 步骤宝」图标，双击即用。"
Write-Host "  卸载：运行 $dest\卸载StepGuide.bat"
Write-Host "============================================"
$ans = Read-Host "现在就启动 StepGuide 吗 (Y/N)"
if ($ans -match "^[Yy]") {
    Start-Process $exe -WorkingDirectory $dest
}
