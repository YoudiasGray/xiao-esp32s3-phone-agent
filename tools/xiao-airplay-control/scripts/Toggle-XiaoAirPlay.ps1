[CmdletBinding()]
param(
    [ValidateSet('Toggle', 'Start', 'Stop', 'Restart', 'Status')]
    [string]$Action = 'Toggle',
    [switch]$NoPopup,
    [string]$AirPlayName = '',
    [string]$MonitorHost = '0.0.0.0',
    [int]$MonitorPort = 0,
    [Nullable[bool]]$AutoPort = $null,
    [int]$PortRangeStart = 0,
    [int]$PortRangeEnd = 0,
    [int]$Fps = 4,
    [int]$Quality = 90,
    [string]$DeployConfigPath = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Read-JsonFileSafe {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path) -or -not (Test-Path -LiteralPath $Path)) {
        return $null
    }
    try {
        $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
        if ([string]::IsNullOrWhiteSpace($raw)) {
            return $null
        }
        return ($raw | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Get-JsonProp {
    param($Obj, [string]$Name, $Default = $null)
    if ($null -eq $Obj) { return $Default }
    $prop = $Obj.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $Default }
    return $prop.Value
}

function Resolve-DeployManifest {
    $candidates = @()
    if (-not [string]::IsNullOrWhiteSpace($DeployConfigPath)) {
        $candidates += $DeployConfigPath.Trim()
    }
    $candidates += @(
        (Join-Path $PSScriptRoot 'deploy.json'),
        (Join-Path (Split-Path -Parent $PSScriptRoot) 'deploy.json')
    )
    foreach ($candidate in $candidates) {
        if (-not [string]::IsNullOrWhiteSpace($candidate) -and (Test-Path -LiteralPath $candidate)) {
            $parsed = Read-JsonFileSafe -Path $candidate
            if ($null -ne $parsed) {
                return [pscustomobject]@{
                    Path = (Resolve-Path -LiteralPath $candidate).Path
                    Dir  = (Split-Path -Parent (Resolve-Path -LiteralPath $candidate).Path)
                    Data = $parsed
                }
            }
        }
    }
    return $null
}

$Deploy = Resolve-DeployManifest
$DeployData = if ($Deploy) { $Deploy.Data } else { $null }

function Resolve-FrameworkDir {
    $candidates = @()
    if (-not [string]::IsNullOrWhiteSpace($env:XIAO_FRAMEWORK_DIR)) {
        $candidates += $env:XIAO_FRAMEWORK_DIR.Trim()
    }
    $fromDeploy = [string](Get-JsonProp $DeployData 'framework_dir' '')
    if (-not [string]::IsNullOrWhiteSpace($fromDeploy)) {
        $candidates += $fromDeploy.Trim()
    }
    $candidates += @(
        (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))),
        (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
        (Get-Location).Path
    )
    foreach ($candidate in $candidates) {
        if (-not [string]::IsNullOrWhiteSpace($candidate)) {
            $probe = Join-Path $candidate 'vision\headless_airplay.py'
            if (Test-Path -LiteralPath $probe) {
                return (Resolve-Path -LiteralPath $candidate).Path
            }
        }
    }
    throw '未找到包含 vision\headless_airplay.py 的 XIAO 框架目录。请通过 deploy.json 或 XIAO_FRAMEWORK_DIR 指定。'
}

function Resolve-RuntimeDir {
    if (-not [string]::IsNullOrWhiteSpace($env:XIAO_RUNTIME_DIR)) {
        return $env:XIAO_RUNTIME_DIR.Trim()
    }
    $fromDeploy = [string](Get-JsonProp $DeployData 'runtime_dir' '')
    if (-not [string]::IsNullOrWhiteSpace($fromDeploy)) {
        return $fromDeploy.Trim()
    }
    $localAppData = if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $env:LOCALAPPDATA
    } else {
        [System.Environment]::GetFolderPath([System.Environment+SpecialFolder]::LocalApplicationData)
    }
    return (Join-Path $localAppData 'XiaoAirPlay\runtime')
}

function Resolve-LiveDir {
    param([string]$FrameworkDir)
    if (-not [string]::IsNullOrWhiteSpace($env:XIAO_LIVE_FRAME_DIR)) {
        return $env:XIAO_LIVE_FRAME_DIR.Trim()
    }
    $fromDeploy = [string](Get-JsonProp $DeployData 'live_dir' '')
    if (-not [string]::IsNullOrWhiteSpace($fromDeploy)) {
        return $fromDeploy.Trim()
    }
    return (Join-Path $FrameworkDir 'vision\.live')
}

function Resolve-AuditLogDir {
    param([string]$FrameworkDir)
    if (-not [string]::IsNullOrWhiteSpace($env:XIAO_AUDIT_LOG_DIR)) {
        return $env:XIAO_AUDIT_LOG_DIR.Trim()
    }
    $fromDeploy = [string](Get-JsonProp $DeployData 'log_dir' '')
    if (-not [string]::IsNullOrWhiteSpace($fromDeploy)) {
        return $fromDeploy.Trim()
    }
    return (Join-Path $FrameworkDir 'logs')
}

function Resolve-PythonExe {
    if (-not [string]::IsNullOrWhiteSpace($env:XIAO_PYTHON_EXE)) {
        $p = $env:XIAO_PYTHON_EXE.Trim()
        if (Test-Path -LiteralPath $p) { return $p }
    }
    $fromDeploy = [string](Get-JsonProp $DeployData 'python_exe' '')
    if (-not [string]::IsNullOrWhiteSpace($fromDeploy) -and (Test-Path -LiteralPath $fromDeploy.Trim())) {
        return $fromDeploy.Trim()
    }
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { $cmd = Get-Command python -ErrorAction SilentlyContinue }
    if ($null -ne $cmd -and (Test-Path -LiteralPath $cmd.Source)) {
        return $cmd.Source
    }
    throw '未找到 Python 解释器。请通过 deploy.json 或 XIAO_PYTHON_EXE 指定。'
}

function Resolve-LauncherScript {
    $fromDeploy = [string](Get-JsonProp $DeployData 'launcher_script' '')
    if (-not [string]::IsNullOrWhiteSpace($fromDeploy)) {
        $candidate = $fromDeploy.Trim()
        if (-not [System.IO.Path]::IsPathRooted($candidate) -and $Deploy) {
            $candidate = Join-Path $Deploy.Dir $candidate
        }
        if (Test-Path -LiteralPath $candidate) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    $local = Join-Path $PSScriptRoot 'xiao_airplay_launcher.py'
    if (Test-Path -LiteralPath $local) {
        return (Resolve-Path -LiteralPath $local).Path
    }
    throw "未找到启动器脚本：$local"
}

$RuntimeDir = Resolve-RuntimeDir
$RuntimeLog = Join-Path $RuntimeDir 'headless_airplay.log'
$PidFile = Join-Path $RuntimeDir 'headless_airplay.pid'
$UserConfigFile = Join-Path $RuntimeDir 'config.json'
$UserConfig = Read-JsonFileSafe -Path $UserConfigFile

$EffectiveAirPlayName = if (-not [string]::IsNullOrWhiteSpace($AirPlayName)) {
    $AirPlayName.Trim()
} elseif (-not [string]::IsNullOrWhiteSpace([string](Get-JsonProp $UserConfig 'airplay_name' ''))) {
    ([string](Get-JsonProp $UserConfig 'airplay_name' '')).Trim()
} else {
    'XIAO-Phone-Agent'
}

$DeployDefaultPort = [int](Get-JsonProp $DeployData 'default_monitor_port' 8768)
if ($DeployDefaultPort -lt 1024 -or $DeployDefaultPort -gt 65535) { $DeployDefaultPort = 8768 }

$CfgPort = [int](Get-JsonProp $UserConfig 'monitor_port' 0)
$EffectivePort = if ($MonitorPort -gt 0) {
    $MonitorPort
} elseif ($CfgPort -ge 1024 -and $CfgPort -le 65535) {
    $CfgPort
} else {
    $DeployDefaultPort
}

$CfgAutoPort = Get-JsonProp $UserConfig 'auto_port' $null
$DeployAutoPort = Get-JsonProp $DeployData 'auto_port' $true
$EffectiveAutoPort = if ($null -ne $AutoPort) {
    [bool]$AutoPort
} elseif ($null -ne $CfgAutoPort) {
    [bool]$CfgAutoPort
} else {
    [bool]$DeployAutoPort
}

$CfgRangeStart = [int](Get-JsonProp $UserConfig 'port_range_start' 0)
$DeployRangeStart = [int](Get-JsonProp $DeployData 'port_range_start' 8768)
$EffectiveRangeStart = if ($PortRangeStart -ge 1024 -and $PortRangeStart -le 65535) {
    $PortRangeStart
} elseif ($CfgRangeStart -ge 1024 -and $CfgRangeStart -le 65535) {
    $CfgRangeStart
} else {
    $DeployRangeStart
}

$CfgRangeEnd = [int](Get-JsonProp $UserConfig 'port_range_end' 0)
$DeployRangeEnd = [int](Get-JsonProp $DeployData 'port_range_end' 8799)
$EffectiveRangeEnd = if ($PortRangeEnd -ge 1024 -and $PortRangeEnd -le 65535) {
    $PortRangeEnd
} elseif ($CfgRangeEnd -ge 1024 -and $CfgRangeEnd -le 65535) {
    $CfgRangeEnd
} else {
    $DeployRangeEnd
}
if ($EffectiveRangeEnd -lt $EffectiveRangeStart) {
    $EffectiveRangeEnd = [Math]::Min(65535, $EffectiveRangeStart + 31)
}

function Quote-Arg {
    param([string]$Value)
    if ($null -eq $Value) { return '""' }
    if ($Value -notmatch '[\s"]') { return $Value }
    $escaped = $Value -replace '(\\*)"', '$1$1\"'
    $escaped = $escaped -replace '(\\+)$', '$1$1'
    return '"' + $escaped + '"'
}

function Convert-JsonTimestampToUtc {
    param($Value)
    try {
        if ($null -eq $Value) { return $null }
        if ($Value -is [datetimeoffset]) {
            return $Value.ToUniversalTime()
        }
        if ($Value -is [datetime]) {
            $dt = if ($Value.Kind -eq [System.DateTimeKind]::Unspecified) {
                [datetime]::SpecifyKind($Value, [System.DateTimeKind]::Utc)
            } else {
                $Value.ToUniversalTime()
            }
            return [datetimeoffset]$dt
        }
        $s = [string]$Value
        if ([string]::IsNullOrWhiteSpace($s)) { return $null }
        return [datetimeoffset]::Parse(
            $s,
            [System.Globalization.CultureInfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::AssumeUniversal
        ).ToUniversalTime()
    } catch {
        return $null
    }
}

function Convert-CimDateToUtcIso {
    param($CimDate)
    try {
        if ($null -eq $CimDate) { return $null }
        if ($CimDate -is [datetime]) {
            return $CimDate.ToUniversalTime().ToString('o')
        }
        $dt = [System.Management.ManagementDateTimeConverter]::ToDateTime([string]$CimDate)
        return $dt.ToUniversalTime().ToString('o')
    } catch {
        return $null
    }
}

function Get-ListeningPortFromCmdLine {
    param([string]$CmdLine)
    if ([string]::IsNullOrWhiteSpace($CmdLine)) { return $null }
    $m = [regex]::Match($CmdLine, '--monitor-port(?:=|\s+)(\d+)')
    if ($m.Success) {
        $p = 0
        if ([int]::TryParse($m.Groups[1].Value, [ref]$p) -and $p -ge 1024 -and $p -le 65535) {
            return $p
        }
    }
    return $null
}

function Get-XiaoAirPlayState {
    $procs = @(Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue)
    $supervisors = @()
    foreach ($p in $procs) {
        $name = [string]$p.Name
        $cmd = [string]$p.CommandLine
        if (($name -match '^python(w)?\.exe$') -and ($cmd -match 'vision\.headless_airplay|xiao_airplay_launcher\.py')) {
            $supervisors += $p
        }
    }

    $supPids = @($supervisors | ForEach-Object { [int]$_.ProcessId })
    $escapedName = [regex]::Escape($EffectiveAirPlayName)
    $uxplay = @()
    foreach ($p in $procs) {
        $name = [string]$p.Name
        $cmd = [string]$p.CommandLine
        $parentId = [int]$p.ParentProcessId
        if ($name -ieq 'uxplay.exe') {
            if (($cmd -match $escapedName) -or ($supPids -contains $parentId)) {
                $uxplay += $p
            }
        }
    }

    $pidData = Read-JsonFileSafe -Path $PidFile
    $pidFileExists = Test-Path -LiteralPath $PidFile
    $stalePidFile = $false
    $activePort = $null

    foreach ($sup in $supervisors) {
        $cmdPort = Get-ListeningPortFromCmdLine -CmdLine ([string]$sup.CommandLine)
        if ($null -ne $cmdPort) {
            $activePort = $cmdPort
            break
        }
    }

    if ($pidFileExists) {
        $recordedPid = [int](Get-JsonProp $pidData 'pid' 0)
        $recordedUtcVal = Get-JsonProp $pidData 'pid_start_utc' $null
        $matchedSup = $null
        if ($recordedPid -gt 0) {
            $matchedSup = $supervisors | Where-Object { [int]$_.ProcessId -eq $recordedPid } | Select-Object -First 1
        }
        if ($null -eq $matchedSup) {
            $stalePidFile = $true
        } else {
            $recordedDto = Convert-JsonTimestampToUtc -Value $recordedUtcVal
            $actualUtc = Convert-CimDateToUtcIso -CimDate $matchedSup.CreationDate
            $actualDto = Convert-JsonTimestampToUtc -Value $actualUtc
            if ($null -ne $recordedDto -and $null -ne $actualDto) {
                $delta = [Math]::Abs(($actualDto - $recordedDto).TotalSeconds)
                if ($delta -gt 5) {
                    $stalePidFile = $true
                }
            }
        }

        if ($null -eq $activePort -and -not $stalePidFile) {
            $pfPort = [int](Get-JsonProp $pidData 'monitor_port' 0)
            if ($pfPort -ge 1024 -and $pfPort -le 65535) {
                $activePort = $pfPort
            }
        }
    }

    $isRunning = ($supervisors.Count -gt 0) -or ($uxplay.Count -gt 0)
    return [pscustomobject]@{
        IsRunning     = $isRunning
        Supervisors   = $supervisors
        UxPlay        = $uxplay
        PidFileExists = $pidFileExists
        StalePidFile  = $stalePidFile
        ActivePort    = $activePort
    }
}

function Remove-StalePidFile {
    if (Test-Path -LiteralPath $PidFile) {
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        return $true
    }
    return $false
}

function Get-PortOwner {
    param(
        [int]$Port,
        [int[]]$ExcludePids = @()
    )
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    foreach ($listener in $listeners) {
        $ownerPid = [int]$listener.OwningProcess
        if (($ownerPid -gt 0) -and ($ExcludePids -notcontains $ownerPid)) {
            $ownerProc = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
            $ownerName = if ($ownerProc) { $ownerProc.ProcessName } else { 'unknown' }
            return [pscustomobject]@{
                Pid  = $ownerPid
                Name = $ownerName
            }
        }
    }
    return $null
}

function Test-PortBindable {
    param([int]$Port)
    $tcp = $null
    try {
        $tcp = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Any, $Port)
        $tcp.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($null -ne $tcp) {
            try { $tcp.Stop() } catch {}
        }
    }
}

function Resolve-AvailableMonitorPort {
    param(
        [int]$PreferredPort,
        [bool]$AllowAuto,
        [int]$RangeStart,
        [int]$RangeEnd,
        [int[]]$ExcludePids = @()
    )
    $firstOwner = Get-PortOwner -Port $PreferredPort -ExcludePids $ExcludePids
    if (($null -eq $firstOwner) -and (Test-PortBindable -Port $PreferredPort)) {
        return [pscustomobject]@{
            Port          = $PreferredPort
            AutoSwitched  = $false
            ConflictOwner = $null
        }
    }

    $conflictDesc = if ($null -ne $firstOwner) {
        "$($firstOwner.Name) (PID=$($firstOwner.Pid))"
    } else {
        "系统或本地套接字"
    }

    if (-not $AllowAuto) {
        throw "端口 $PreferredPort 已被其他进程占用：$conflictDesc。请更换端口或开启「自动探测空闲端口」。"
    }

    $candidates = New-Object 'System.Collections.Generic.List[int]'
    $upperBound = [Math]::Min(65535, [Math]::Max($RangeEnd, $PreferredPort + 32))
    for ($p = $PreferredPort + 1; $p -le $upperBound; $p++) {
        $candidates.Add($p)
    }
    for ($p = $RangeStart; $p -le $RangeEnd; $p++) {
        if ($p -ne $PreferredPort -and -not $candidates.Contains($p)) {
            $candidates.Add($p)
        }
    }

    foreach ($candidate in $candidates) {
        $owner = Get-PortOwner -Port $candidate -ExcludePids $ExcludePids
        if (($null -eq $owner) -and (Test-PortBindable -Port $candidate)) {
            return [pscustomobject]@{
                Port          = $candidate
                AutoSwitched  = $true
                ConflictOwner = $conflictDesc
            }
        }
    }

    throw "首选端口 $PreferredPort 已被占用（$conflictDesc），且扫描范围 $RangeStart..$upperBound 内无可用空闲端口。"
}

function Test-XiaoMonitorHealth {
    param([int]$Port)
    $healthUrl = "http://127.0.0.1:$Port/api/health"
    try {
        $resp = Invoke-RestMethod -Uri $healthUrl -Method Get -TimeoutSec 2
        if ($null -eq $resp -or $resp.ok -ne $true) {
            return $null
        }
        $airplayProp = $resp.PSObject.Properties['airplay']
        if ($null -eq $airplayProp -or $null -eq $airplayProp.Value) {
            return $null
        }
        return $resp
    } catch {
        return $null
    }
}

function Show-StatusToast {
    param(
        [ValidateSet('Started', 'Stopped', 'AlreadyRunning', 'AlreadyStopped', 'Error')]
        [string]$Kind,
        [string]$Title,
        [string]$Body,
        [string]$LinkUrl = ''
    )

    if ($NoPopup) {
        return
    }

    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
        Add-Type -AssemblyName System.Drawing -ErrorAction Stop

        [System.Windows.Forms.Application]::EnableVisualStyles()

        $accentHex = switch ($Kind) {
            'Started'        { '#22C55E' }
            'AlreadyRunning' { '#22C55E' }
            'Stopped'        { '#94A3B8' }
            'AlreadyStopped' { '#94A3B8' }
            'Error'          { '#EF4444' }
        }
        $durationMs = switch ($Kind) {
            'Started'        { 4000 }
            'AlreadyRunning' { 3500 }
            'Stopped'        { 3000 }
            'AlreadyStopped' { 2500 }
            'Error'          { 6000 }
        }

        $form = New-Object System.Windows.Forms.Form
        $form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
        $form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
        $form.TopMost = $true
        $form.ShowInTaskbar = $false
        $form.BackColor = [System.Drawing.ColorTranslator]::FromHtml('#1E293B')
        $form.Width = 360
        $form.Height = if ([string]::IsNullOrWhiteSpace($LinkUrl)) { 96 } else { 118 }

        $workArea = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
        $form.Location = New-Object System.Drawing.Point(
            ($workArea.Right - $form.Width - 16),
            ($workArea.Bottom - $form.Height - 16)
        )

        $accent = New-Object System.Windows.Forms.Panel
        $accent.Dock = [System.Windows.Forms.DockStyle]::Left
        $accent.Width = 6
        $accent.BackColor = [System.Drawing.ColorTranslator]::FromHtml($accentHex)
        $form.Controls.Add($accent)

        $titleLbl = New-Object System.Windows.Forms.Label
        $titleLbl.Text = $Title
        $titleLbl.ForeColor = [System.Drawing.Color]::White
        $titleLbl.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 10.5, [System.Drawing.FontStyle]::Bold)
        $titleLbl.Location = New-Object System.Drawing.Point(18, 12)
        $titleLbl.Size = New-Object System.Drawing.Size(326, 24)
        $form.Controls.Add($titleLbl)

        $bodyLbl = New-Object System.Windows.Forms.Label
        $bodyLbl.Text = $Body
        $bodyLbl.ForeColor = [System.Drawing.ColorTranslator]::FromHtml('#CBD5E1')
        $bodyLbl.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
        $bodyLbl.Location = New-Object System.Drawing.Point(18, 40)
        $bodyLbl.Size = New-Object System.Drawing.Size(326, 42)
        $form.Controls.Add($bodyLbl)

        if (-not [string]::IsNullOrWhiteSpace($LinkUrl)) {
            $link = New-Object System.Windows.Forms.LinkLabel
            $link.Text = $LinkUrl
            $link.LinkColor = [System.Drawing.ColorTranslator]::FromHtml('#38BDF8')
            $link.ActiveLinkColor = [System.Drawing.ColorTranslator]::FromHtml('#7DD3FC')
            $link.VisitedLinkColor = [System.Drawing.ColorTranslator]::FromHtml('#38BDF8')
            $link.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
            $link.Location = New-Object System.Drawing.Point(18, 86)
            $link.Size = New-Object System.Drawing.Size(326, 22)
            $capturedUrl = $LinkUrl
            $link.add_LinkClicked({
                try {
                    Start-Process -FilePath $capturedUrl | Out-Null
                } catch {
                }
                $form.Close()
            })
            $form.Controls.Add($link)
        }

        $closeHandler = { $form.Close() }
        $form.add_Click($closeHandler)
        $titleLbl.add_Click($closeHandler)
        $bodyLbl.add_Click($closeHandler)

        $timer = New-Object System.Windows.Forms.Timer
        $timer.Interval = $durationMs
        $timer.add_Tick({
            $timer.Stop()
            $form.Close()
        })
        $form.add_Shown({ $timer.Start() })

        [void]$form.ShowDialog()
        $timer.Dispose()
        $form.Dispose()
    } catch {
    }
}

function Stop-XiaoAirPlay {
    $state = Get-XiaoAirPlayState
    foreach ($sup in $state.Supervisors) {
        Stop-Process -Id ([int]$sup.ProcessId) -Force -ErrorAction SilentlyContinue
    }
    foreach ($ux in $state.UxPlay) {
        Stop-Process -Id ([int]$ux.ProcessId) -Force -ErrorAction SilentlyContinue
    }

    $deadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $deadline) {
        $current = Get-XiaoAirPlayState
        if (-not $current.IsRunning) {
            break
        }
        foreach ($sup in $current.Supervisors) {
            Stop-Process -Id ([int]$sup.ProcessId) -Force -ErrorAction SilentlyContinue
        }
        foreach ($ux in $current.UxPlay) {
            Stop-Process -Id ([int]$ux.ProcessId) -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 200
    }

    $finalState = Get-XiaoAirPlayState
    if ($finalState.IsRunning) {
        $remSup = @($finalState.Supervisors | ForEach-Object { [int]$_.ProcessId }) -join ','
        $remUx = @($finalState.UxPlay | ForEach-Object { [int]$_.ProcessId }) -join ','
        throw "停止 XIAO 镜像服务超时：仍有残留进程未能结束（Supervisors=[$remSup], UxPlay=[$remUx]）。"
    }

    [void](Remove-StalePidFile)
}

function Start-XiaoAirPlay {
    $pythonExe = Resolve-PythonExe
    $launcherScript = Resolve-LauncherScript
    $frameworkDir = Resolve-FrameworkDir
    $liveDir = Resolve-LiveDir -FrameworkDir $frameworkDir
    $auditLogDir = Resolve-AuditLogDir -FrameworkDir $frameworkDir

    [void](Remove-StalePidFile)

    $existing = Get-XiaoAirPlayState
    $supPids = @($existing.Supervisors | ForEach-Object { [int]$_.ProcessId })

    $portInfo = Resolve-AvailableMonitorPort `
        -PreferredPort $EffectivePort `
        -AllowAuto $EffectiveAutoPort `
        -RangeStart $EffectiveRangeStart `
        -RangeEnd $EffectiveRangeEnd `
        -ExcludePids $supPids

    $chosenPort = [int]$portInfo.Port

    New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null
    New-Item -ItemType Directory -Path $liveDir -Force | Out-Null
    New-Item -ItemType Directory -Path $auditLogDir -Force | Out-Null

    $argList = @(
        (Quote-Arg $pythonExe),
        (Quote-Arg $launcherScript),
        '--framework-dir', (Quote-Arg $frameworkDir),
        '--live-dir', (Quote-Arg $liveDir),
        '--log-dir', (Quote-Arg $auditLogDir),
        '--runtime-log', (Quote-Arg $RuntimeLog),
        '--config-path', (Quote-Arg $UserConfigFile),
        '--pid-file', (Quote-Arg $PidFile),
        '--name', (Quote-Arg $EffectiveAirPlayName),
        '--monitor-host', (Quote-Arg $MonitorHost),
        '--monitor-port', ([string]$chosenPort),
        '--fps', ([string]$Fps),
        '--quality', ([string]$Quality)
    )
    $cmdLine = $argList -join ' '

    $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{
        ShowWindow = [uint16]0
    }
    $createResult = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine               = $cmdLine
        CurrentDirectory          = $frameworkDir
        ProcessStartupInformation = $startup
    }
    if ([int]$createResult.ReturnValue -ne 0) {
        throw "Win32_Process.Create 启动失败，返回码：$($createResult.ReturnValue)"
    }
    $launchedPid = [int]$createResult.ProcessId

    $deadline = (Get-Date).AddSeconds(25)
    $healthy = $false
    $latestState = $null

    while ((Get-Date) -lt $deadline) {
        $supAlive = Get-Process -Id $launchedPid -ErrorAction SilentlyContinue
        if ($null -eq $supAlive) {
            break
        }

        $latestState = Get-XiaoAirPlayState
        if ($latestState.UxPlay.Count -gt 0) {
            $healthResp = Test-XiaoMonitorHealth -Port $chosenPort
            if ($null -ne $healthResp) {
                $healthy = $true
                break
            }
        }
        Start-Sleep -Milliseconds 300
    }

    if (-not $healthy) {
        $tailText = ''
        if (Test-Path -LiteralPath $RuntimeLog) {
            $tailLines = @(Get-Content -LiteralPath $RuntimeLog -Tail 10 -Encoding UTF8 -ErrorAction SilentlyContinue)
            if ($tailLines.Count -gt 0) {
                $tailText = "`n最近日志：`n" + ($tailLines -join "`n")
            }
        }
        try {
            Stop-XiaoAirPlay
        } catch {
        }
        throw "XIAO 镜像服务启动未在 25 秒内就绪（端口 $chosenPort）。$tailText"
    }

    $launchedProcCim = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$launchedPid" -ErrorAction SilentlyContinue
    $pidStartUtc = Convert-CimDateToUtcIso -CimDate ($launchedProcCim.CreationDate)
    $uxPids = @($latestState.UxPlay | ForEach-Object { [int]$_.ProcessId })

    $pidPayload = [ordered]@{
        pid            = $launchedPid
        pid_start_utc  = $pidStartUtc
        uxplay_pids    = $uxPids
        started_at     = (Get-Date).ToString('o')
        framework_dir  = $frameworkDir
        live_dir       = $liveDir
        name           = $EffectiveAirPlayName
        preferred_port = $EffectivePort
        monitor_port   = $chosenPort
        auto_port      = $EffectiveAutoPort
        auto_switched  = [bool]$portInfo.AutoSwitched
        conflict_owner = $portInfo.ConflictOwner
        monitor_url    = "http://127.0.0.1:$chosenPort/"
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($PidFile, ($pidPayload | ConvertTo-Json -Depth 4), $utf8NoBom)

    return $pidPayload
}

function Format-StartSummary {
    param([System.Collections.IDictionary]$Started, [string]$Prefix = 'XIAO 镜像服务已启动')
    $portNote = if ($Started.auto_switched) {
        "端口 $($Started.monitor_port)（原首选 $EffectivePort 已被 $($Started.conflict_owner) 占用，已自动切换）"
    } else {
        "端口 $($Started.monitor_port)"
    }
    return "${Prefix}：AirPlay=$($Started.name) | $portNote | PID=$($Started.pid) | UxPlay=$($Started.uxplay_pids -join ',')"
}

try {
    $state = Get-XiaoAirPlayState

    switch ($Action) {
        'Status' {
            $probePort = if ($state.ActivePort) { [int]$state.ActivePort } else { $EffectivePort }
            $health = Test-XiaoMonitorHealth -Port $probePort
            $supPids = @($state.Supervisors | ForEach-Object { [int]$_.ProcessId })
            $portOwner = Get-PortOwner -Port $probePort -ExcludePids $supPids

            $airplayStatus = $null
            if ($null -ne $health -and $null -ne $health.airplay.PSObject.Properties['status']) {
                $airplayStatus = [string]$health.airplay.status
            }

            $statusObj = [ordered]@{
                running         = $state.IsRunning
                healthy         = ($null -ne $health)
                airplay_status  = $airplayStatus
                supervisor_pids = $supPids
                uxplay_pids     = @($state.UxPlay | ForEach-Object { [int]$_.ProcessId })
                airplay_name    = $EffectiveAirPlayName
                configured_port = $EffectivePort
                monitor_port    = $probePort
                auto_port       = $EffectiveAutoPort
                monitor_url     = "http://127.0.0.1:$probePort/"
                runtime_log     = $RuntimeLog
                pid_file        = $PidFile
                stale_pid_file  = $state.StalePidFile
                port_owner      = if ($portOwner) { "$($portOwner.Name) (PID=$($portOwner.Pid))" } else { $null }
            }
            Write-Output ($statusObj | ConvertTo-Json -Depth 4)
            exit 0
        }
        'Start' {
            if ($state.IsRunning) {
                $runningPort = if ($state.ActivePort) { [int]$state.ActivePort } else { $EffectivePort }
                $msg = "AirPlay: $EffectiveAirPlayName（已处于运行状态，端口 $runningPort）"
                Write-Output $msg
                Show-StatusToast -Kind 'AlreadyRunning' -Title 'XIAO 镜像服务运行中' -Body $msg -LinkUrl "http://127.0.0.1:$runningPort/"
                exit 0
            }
            $started = Start-XiaoAirPlay
            $summary = Format-StartSummary -Started $started
            Write-Output $summary
            Show-StatusToast -Kind 'Started' -Title 'XIAO 镜像服务已启动' -Body "AirPlay: $EffectiveAirPlayName（端口 $($started.monitor_port)）`n后台独立运行中，可点击下方打开监控台" -LinkUrl $started.monitor_url
            exit 0
        }
        'Stop' {
            if (-not $state.IsRunning) {
                $removed = Remove-StalePidFile
                $msg = if ($removed) {
                    'XIAO 镜像服务当前未运行（已清理过期 PID 文件）。'
                } else {
                    'XIAO 镜像服务当前未运行。'
                }
                Write-Output $msg
                Show-StatusToast -Kind 'AlreadyStopped' -Title 'XIAO 镜像服务已关闭' -Body $msg
                exit 0
            }
            Stop-XiaoAirPlay
            Write-Output 'XIAO 镜像服务已停止。'
            Show-StatusToast -Kind 'Stopped' -Title 'XIAO 镜像服务已停止' -Body 'AirPlay 接收与后台监控服务已安全关闭。'
            exit 0
        }
        'Restart' {
            if ($state.IsRunning) {
                Stop-XiaoAirPlay
                Start-Sleep -Milliseconds 300
            } else {
                [void](Remove-StalePidFile)
            }
            $started = Start-XiaoAirPlay
            $summary = Format-StartSummary -Started $started -Prefix 'XIAO 镜像服务已重启'
            Write-Output $summary
            Show-StatusToast -Kind 'Started' -Title 'XIAO 镜像服务已重启' -Body "AirPlay: $EffectiveAirPlayName（端口 $($started.monitor_port)）`n后台独立运行中，可点击下方打开监控台" -LinkUrl $started.monitor_url
            exit 0
        }
        'Toggle' {
            if ($state.IsRunning) {
                Stop-XiaoAirPlay
                Write-Output 'XIAO 镜像服务已停止。'
                Show-StatusToast -Kind 'Stopped' -Title 'XIAO 镜像服务已停止' -Body 'AirPlay 接收与后台监控服务已安全关闭。'
                exit 0
            } else {
                $started = Start-XiaoAirPlay
                $summary = Format-StartSummary -Started $started
                Write-Output $summary
                Show-StatusToast -Kind 'Started' -Title 'XIAO 镜像服务已启动' -Body "AirPlay: $EffectiveAirPlayName（端口 $($started.monitor_port)）`n后台独立运行中，可点击下方打开监控台" -LinkUrl $started.monitor_url
                exit 0
            }
        }
    }
} catch {
    $errMsg = $_.Exception.Message
    Write-Error $errMsg
    Show-StatusToast -Kind 'Error' -Title 'XIAO 镜像服务操作失败' -Body $errMsg
    exit 1
}
