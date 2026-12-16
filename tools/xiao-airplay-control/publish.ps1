[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$PublishDir,
    [string]$FrameworkDir = '',
    [string]$RuntimeDir = '',
    [string]$LiveDir = '',
    [string]$LogDir = '',
    [string]$PythonExe = '',
    [string]$LegacyScriptsDir = '',
    [int]$DefaultMonitorPort = 8768,
    [int]$AutoPortMin = 8768,
    [int]$AutoPortMax = 8799,
    [switch]$CleanLegacySource,
    [switch]$AllowNonMain
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ProjectDir = $PSScriptRoot
$CsprojPath = Join-Path $ProjectDir 'XiaoAirPlayControl.csproj'
$ToggleSource = Join-Path $ProjectDir 'scripts\Toggle-XiaoAirPlay.ps1'
$LauncherSource = Join-Path $ProjectDir 'scripts\xiao_airplay_launcher.py'
$RepoRoot = (Resolve-Path (Join-Path $ProjectDir '..\..')).Path

if (-not (Test-Path -LiteralPath $CsprojPath)) {
    throw "未找到工程文件：$CsprojPath"
}

$GitBranch = (& git -C $RepoRoot rev-parse --abbrev-ref HEAD 2>$null).Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($GitBranch)) {
    throw "无法读取 Git 分支信息：$RepoRoot"
}

if (-not $AllowNonMain) {
    if ($GitBranch -ne 'main') {
        throw "发布被拒绝：当前分支为 '$GitBranch'，规范要求必须从干净的 'main' 分支编译发布（如确需调试可显式传 -AllowNonMain）。"
    }
    $dirtyTracked = @(& git -C $RepoRoot status --porcelain --untracked-files=no)
    if ($dirtyTracked.Count -gt 0) {
        throw "发布被拒绝：仓库存在未提交的已跟踪修改，请先提交或清理后再发布：`n$($dirtyTracked -join "`n")"
    }
}

$GitShortSha = (& git -C $RepoRoot rev-parse --short HEAD 2>$null).Trim()
if ([string]::IsNullOrWhiteSpace($GitShortSha)) {
    $GitShortSha = 'unknown'
}

$BuildDateStamp = Get-Date -Format 'yyyyMMdd'
$BuildYear = Get-Date -Format 'yyyy'
$BuildMonthDay = Get-Date -Format 'MMdd'
$AppBaseVersion = '1.2.0'
$FullVersion = "v$AppBaseVersion-$BuildDateStamp.$GitShortSha"

$runningUi = @(Get-Process -Name 'XiaoAirPlayControl' -ErrorAction SilentlyContinue)
if ($runningUi.Count -gt 0) {
    $pids = ($runningUi | ForEach-Object { $_.Id }) -join ', '
    throw "发布中止：检测到 XiaoAirPlayControl.exe 正在运行 (PID=$pids)，请先关闭控制窗口后再发布。"
}

$ResolvedFrameworkDir = if (-not [string]::IsNullOrWhiteSpace($FrameworkDir)) {
    (Resolve-Path -LiteralPath $FrameworkDir).Path
} else {
    $RepoRoot
}

$ResolvedRuntimeDir = if (-not [string]::IsNullOrWhiteSpace($RuntimeDir)) {
    $RuntimeDir
} else {
    $localAppData = if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $env:LOCALAPPDATA
    } else {
        [System.Environment]::GetFolderPath([System.Environment+SpecialFolder]::LocalApplicationData)
    }
    Join-Path $localAppData 'XiaoAirPlay\runtime'
}

$ResolvedLiveDir = if (-not [string]::IsNullOrWhiteSpace($LiveDir)) {
    $LiveDir
} else {
    Join-Path $ResolvedFrameworkDir 'vision\.live'
}

$ResolvedLogDir = if (-not [string]::IsNullOrWhiteSpace($LogDir)) {
    $LogDir
} else {
    Join-Path $ResolvedFrameworkDir 'logs'
}

$ResolvedPythonExe = if (-not [string]::IsNullOrWhiteSpace($PythonExe)) {
    $PythonExe
} else {
    $pyCmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($null -ne $pyCmd) { $pyCmd.Source } else { 'python' }
}

$StagingDir = Join-Path ([System.IO.Path]::GetTempPath()) ("xiao-airplay-publish-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $StagingDir -Force | Out-Null

try {
    Write-Host "[publish] Version: $FullVersion (branch=$GitBranch)"
    Write-Host "[publish] Building from $CsprojPath ..."

    $publishArgs = @(
        'publish', $CsprojPath,
        '-c', 'Release',
        '-r', 'win-x64',
        '--self-contained', 'false',
        '-o', $StagingDir,
        '-p:PublishSingleFile=true',
        '-p:DebugType=None',
        '-p:DebugSymbols=false',
        "-p:AppBaseVersion=$AppBaseVersion",
        "-p:BuildDateStamp=$BuildDateStamp",
        "-p:BuildYear=$BuildYear",
        "-p:BuildMonthDay=$BuildMonthDay",
        "-p:GitShortSha=$GitShortSha"
    )
    & dotnet @publishArgs
    if ($LASTEXITCODE -ne 0) {
        throw "dotnet publish 失败，退出码：$LASTEXITCODE"
    }

    $stagedExe = Join-Path $StagingDir 'XiaoAirPlayControl.exe'
    if (-not (Test-Path -LiteralPath $stagedExe)) {
        throw "未生成发布产物：$stagedExe"
    }

    New-Item -ItemType Directory -Path $PublishDir -Force | Out-Null
    $ResolvedPublishDir = (Resolve-Path -LiteralPath $PublishDir).Path

    Copy-Item -LiteralPath $stagedExe -Destination (Join-Path $ResolvedPublishDir 'XiaoAirPlayControl.exe') -Force
    Copy-Item -LiteralPath $ToggleSource -Destination (Join-Path $ResolvedPublishDir 'Toggle-XiaoAirPlay.ps1') -Force
    Copy-Item -LiteralPath $LauncherSource -Destination (Join-Path $ResolvedPublishDir 'xiao_airplay_launcher.py') -Force

    $deployPayload = [ordered]@{
        version              = $FullVersion
        file_version         = "1.2.$BuildYear.$BuildMonthDay"
        git_branch           = $GitBranch
        git_commit           = $GitShortSha
        built_at             = (Get-Date).ToString('o')
        framework_dir        = $ResolvedFrameworkDir
        runtime_dir          = $ResolvedRuntimeDir
        live_dir             = $ResolvedLiveDir
        log_dir              = $ResolvedLogDir
        python_exe           = $ResolvedPythonExe
        toggle_script        = 'Toggle-XiaoAirPlay.ps1'
        launcher_script      = 'xiao_airplay_launcher.py'
        default_monitor_port = $DefaultMonitorPort
        auto_port            = $true
        port_range_start     = $AutoPortMin
        port_range_end       = $AutoPortMax
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText(
        (Join-Path $ResolvedPublishDir 'deploy.json'),
        ($deployPayload | ConvertTo-Json -Depth 4),
        $utf8NoBom
    )

    $versionText = @(
        "Version: $FullVersion"
        "FileVersion: 1.2.$BuildYear.$BuildMonthDay"
        "Branch: $GitBranch"
        "Commit: $GitShortSha"
        "BuiltAt: $($deployPayload.built_at)"
        "FrameworkDir: $ResolvedFrameworkDir"
    ) -join "`n"
    [System.IO.File]::WriteAllText(
        (Join-Path $ResolvedPublishDir 'VERSION.txt'),
        $versionText + "`n",
        $utf8NoBom
    )

    if ($CleanLegacySource) {
        foreach ($legacyDirName in @('src', 'dist')) {
            $legacyPath = Join-Path $ResolvedPublishDir $legacyDirName
            if (Test-Path -LiteralPath $legacyPath) {
                Remove-Item -LiteralPath $legacyPath -Recurse -Force
                Write-Host "[publish] Removed legacy directory: $legacyPath"
            }
        }
    }

    if (-not [string]::IsNullOrWhiteSpace($LegacyScriptsDir) -and (Test-Path -LiteralPath $LegacyScriptsDir)) {
        $publishedToggle = Join-Path $ResolvedPublishDir 'Toggle-XiaoAirPlay.ps1'
        $escapedToggle = $publishedToggle.Replace("'", "''")
        $shimContent = @"
# Auto-generated forwarding shim by publish.ps1 ($FullVersion)
& '$escapedToggle' @args
exit `$LASTEXITCODE
"@
        [System.IO.File]::WriteAllText(
            (Join-Path $LegacyScriptsDir 'Toggle-XiaoAirPlay.ps1'),
            $shimContent,
            $utf8NoBom
        )
        Copy-Item -LiteralPath $LauncherSource -Destination (Join-Path $LegacyScriptsDir 'xiao_airplay_launcher.py') -Force
        Write-Host "[publish] Synced legacy script shim in: $LegacyScriptsDir"
    }

    $verInfo = (Get-Item -LiteralPath (Join-Path $ResolvedPublishDir 'XiaoAirPlayControl.exe')).VersionInfo
    Write-Host "[publish] Done -> $ResolvedPublishDir"
    Write-Host "[publish] FileVersion=$($verInfo.FileVersion) | ProductVersion=$($verInfo.ProductVersion)"
} finally {
    if (Test-Path -LiteralPath $StagingDir) {
        Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
