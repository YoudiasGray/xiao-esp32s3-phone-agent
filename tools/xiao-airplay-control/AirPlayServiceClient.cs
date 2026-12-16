using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;

namespace XiaoAirPlayControl;

public enum ServiceVisualState
{
    Stopped,
    RunningWaiting,
    RunningLive,
    Degraded
}

public enum ServiceAction
{
    Start,
    Stop,
    Restart
}

public sealed record AirPlayStatusSnapshot(
    ServiceVisualState State,
    bool IsSwitchOn,
    string AirPlayName,
    int ConfiguredPort,
    int ActivePort,
    bool AutoPort,
    string MonitorUrl,
    string? LanIp,
    string? LanAdapterName,
    bool BonjourRunning,
    int? SupervisorPid,
    int? UxPlayPid,
    string? AirPlayStreamStatus,
    double? FrameAgeSec,
    string DetailSummary,
    DateTime CheckedAt,
    bool MonitorReachable,
    bool HasStalePidFile,
    string? StalePidNote,
    string? PortConflictOwner);

public sealed class AirPlayServiceClient
{
    public const string DefaultAirPlayName = "XIAO-Phone-Agent";
    private const string PowerShellExe = @"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe";

    private static readonly HttpClient SharedHttpClient = new()
    {
        Timeout = TimeSpan.FromSeconds(5)
    };

    private static readonly string[] ExcludedAdapterKeywords =
    [
        "virtual",
        "hyper-v",
        "vmware",
        "virtualbox",
        "zerotier",
        "tailscale",
        "wi-fi direct",
        "loopback",
        "bluetooth",
        "vpn",
        "tap-",
        "wintun"
    ];

    public DeployManifest Manifest { get; }

    public AirPlayServiceClient()
    {
        Manifest = DeployManifest.Load();
    }

    public UserRuntimeConfig LoadUserConfig() => Manifest.LoadUserConfig();

    public void SavePortSettings(int monitorPort, bool autoPort, int portRangeStart, int portRangeEnd)
        => Manifest.SavePortSettings(monitorPort, autoPort, portRangeStart, portRangeEnd);

    public async Task<AirPlayStatusSnapshot> QueryStatusAsync(CancellationToken ct = default)
    {
        var userCfg = Manifest.LoadUserConfig();
        var pidInfo = ReadPidFile();

        string airPlayName = !string.IsNullOrWhiteSpace(userCfg.AirPlayName)
            ? userCfg.AirPlayName!
            : (!string.IsNullOrWhiteSpace(pidInfo.Name) ? pidInfo.Name! : DefaultAirPlayName);

        var verifiedSupervisors = ProcessIdentity.FindVerifiedSupervisors();
        var supervisorPidSet = verifiedSupervisors.Select(s => s.Pid).ToHashSet();
        var verifiedUxPlays = ProcessIdentity.FindVerifiedUxPlayProcesses(airPlayName, supervisorPidSet);

        int? supervisorPid = verifiedSupervisors.Count > 0 ? verifiedSupervisors[0].Pid : null;
        int? uxPlayPid = verifiedUxPlays.Count > 0 ? verifiedUxPlays[0].Pid : null;

        // Validate PID file strictly against verified live supervisors (never trust raw PID alone).
        bool hasStalePidFile = false;
        string? stalePidNote = null;
        bool pidFileValid = false;

        if (pidInfo.Exists)
        {
            if (pidInfo.SupervisorPid.HasValue)
            {
                var matchedSup = verifiedSupervisors.FirstOrDefault(s => s.Pid == pidInfo.SupervisorPid.Value);
                if (matchedSup is not null)
                {
                    bool timeMatches = true;
                    if (pidInfo.PidStartUtc.HasValue && matchedSup.StartTimeUtc.HasValue)
                    {
                        double delta = Math.Abs((matchedSup.StartTimeUtc.Value - pidInfo.PidStartUtc.Value).TotalSeconds);
                        timeMatches = delta <= 5.0;
                    }
                    pidFileValid = timeMatches;
                }
            }

            if (!pidFileValid && !supervisorPid.HasValue && !uxPlayPid.HasValue)
            {
                hasStalePidFile = true;
                if (pidInfo.SupervisorPid.HasValue)
                {
                    string? occupant = ProcessIdentity.TryGetProcessName(pidInfo.SupervisorPid.Value);
                    stalePidNote = occupant is not null
                        ? $"已忽略过期 PID #{pidInfo.SupervisorPid.Value}（当前为 {occupant}）"
                        : $"已忽略过期 PID #{pidInfo.SupervisorPid.Value}（进程已退出）";
                }
                else
                {
                    stalePidNote = "检测到过期 PID 文件（无对应运行进程）";
                }
            }
        }

        int activePort = verifiedSupervisors.Select(s => s.MonitorPort).FirstOrDefault(p => p.HasValue)
            ?? (pidFileValid && pidInfo.MonitorPort.HasValue ? pidInfo.MonitorPort.Value : userCfg.MonitorPort);

        string monitorUrl = $"http://127.0.0.1:{activePort}/";
        bool bonjourRunning = IsAnyProcessRunning("mDNSResponder");
        var (lanIp, lanAdapterName) = DetectPrimaryLanIpv4();

        var health = await QueryHealthAsync(activePort, ct).ConfigureAwait(false);
        if (health.IsXiaoService && health.UxPlayPid.HasValue && !uxPlayPid.HasValue)
        {
            string? uxName = ProcessIdentity.TryGetProcessName(health.UxPlayPid.Value);
            if (string.Equals(uxName, "uxplay", StringComparison.OrdinalIgnoreCase))
            {
                uxPlayPid = health.UxPlayPid;
            }
        }

        string? portConflictOwner = null;
        if (!health.IsXiaoService)
        {
            var owner = ProcessIdentity.GetTcpPortOwner(activePort, supervisorPidSet);
            if (owner is not null)
            {
                portConflictOwner = owner.Pid > 0
                    ? $"{owner.ProcessName} (PID={owner.Pid})"
                    : owner.ProcessName;
            }
        }

        ServiceVisualState state;
        if (health.IsXiaoService && string.Equals(health.AirPlayStatus, "live", StringComparison.OrdinalIgnoreCase))
        {
            state = ServiceVisualState.RunningLive;
        }
        else if (health.IsXiaoService)
        {
            state = ServiceVisualState.RunningWaiting;
        }
        else if (uxPlayPid.HasValue || supervisorPid.HasValue)
        {
            state = ServiceVisualState.Degraded;
        }
        else
        {
            state = ServiceVisualState.Stopped;
        }

        bool isSwitchOn = state is ServiceVisualState.RunningLive
            or ServiceVisualState.RunningWaiting
            or ServiceVisualState.Degraded;

        string summary = BuildDetailSummary(
            state,
            airPlayName,
            activePort,
            userCfg.AutoPort,
            uxPlayPid,
            supervisorPid,
            health.FrameAgeSec,
            stalePidNote,
            portConflictOwner);

        return new AirPlayStatusSnapshot(
            State: state,
            IsSwitchOn: isSwitchOn,
            AirPlayName: airPlayName,
            ConfiguredPort: userCfg.MonitorPort,
            ActivePort: activePort,
            AutoPort: userCfg.AutoPort,
            MonitorUrl: monitorUrl,
            LanIp: lanIp,
            LanAdapterName: lanAdapterName,
            BonjourRunning: bonjourRunning,
            SupervisorPid: supervisorPid,
            UxPlayPid: uxPlayPid,
            AirPlayStreamStatus: health.AirPlayStatus,
            FrameAgeSec: health.FrameAgeSec,
            DetailSummary: summary,
            CheckedAt: DateTime.Now,
            MonitorReachable: health.IsXiaoService,
            HasStalePidFile: hasStalePidFile,
            StalePidNote: stalePidNote,
            PortConflictOwner: portConflictOwner);
    }

    public async Task<(bool Success, string Message)> RunActionAsync(
        ServiceAction action,
        int monitorPort,
        bool autoPort,
        int portRangeStart,
        int portRangeEnd,
        CancellationToken ct = default)
    {
        string togglePath = Manifest.ToggleScriptPath;
        if (!File.Exists(togglePath))
        {
            return (false, $"未找到控制脚本：{togglePath}");
        }

        string actionName = action switch
        {
            ServiceAction.Start => "Start",
            ServiceAction.Stop => "Stop",
            ServiceAction.Restart => "Restart",
            _ => throw new ArgumentOutOfRangeException(nameof(action))
        };

        string escapedScript = togglePath.Replace("'", "''");
        string autoLiteral = autoPort ? "$true" : "$false";
        string psCommand =
            $"[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); " +
            $"& '{escapedScript}' -Action {actionName} -NoPopup " +
            $"-MonitorPort {monitorPort} -AutoPort:{autoLiteral} " +
            $"-PortRangeStart {portRangeStart} -PortRangeEnd {portRangeEnd}";

        var psi = new ProcessStartInfo
        {
            FileName = PowerShellExe,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        psi.ArgumentList.Add("-NoProfile");
        psi.ArgumentList.Add("-ExecutionPolicy");
        psi.ArgumentList.Add("Bypass");
        psi.ArgumentList.Add("-Command");
        psi.ArgumentList.Add(psCommand);

        using var process = new Process { StartInfo = psi };
        try
        {
            if (!process.Start())
            {
                return (false, "无法启动 PowerShell 控制进程。");
            }
        }
        catch (Exception ex)
        {
            return (false, $"启动控制脚本失败：{ex.Message}");
        }

        var stdoutTask = process.StandardOutput.ReadToEndAsync(ct);
        var stderrTask = process.StandardError.ReadToEndAsync(ct);

        await process.WaitForExitAsync(ct).ConfigureAwait(false);
        string stdout = (await stdoutTask.ConfigureAwait(false)).Trim();
        string stderr = (await stderrTask.ConfigureAwait(false)).Trim();

        string combined = string.Join(
            Environment.NewLine,
            new[] { stdout, stderr }.Where(s => !string.IsNullOrWhiteSpace(s)));

        if (process.ExitCode == 0)
        {
            return (true, string.IsNullOrWhiteSpace(combined)
                ? action switch
                {
                    ServiceAction.Start => "XIAO 镜像服务已启动。",
                    ServiceAction.Stop => "XIAO 镜像服务已停止。",
                    ServiceAction.Restart => "XIAO 镜像服务已重启。",
                    _ => "操作完成。"
                }
                : combined);
        }

        return (false, string.IsNullOrWhiteSpace(combined)
            ? $"操作失败，退出码：{process.ExitCode}"
            : combined);
    }

    private static string BuildDetailSummary(
        ServiceVisualState state,
        string airPlayName,
        int activePort,
        bool autoPort,
        int? uxPlayPid,
        int? supervisorPid,
        double? frameAgeSec,
        string? stalePidNote,
        string? portConflictOwner)
    {
        return state switch
        {
            ServiceVisualState.RunningLive =>
                $"正在接收投屏画面（延迟 {(frameAgeSec.HasValue ? $"{frameAgeSec.Value:F1}s" : "<1s")}），监控 :{activePort} 正常运行。",
            ServiceVisualState.RunningWaiting =>
                $"iPhone 控制中心 → 屏幕镜像 → 选择 {airPlayName}（监控 :{activePort}）",
            ServiceVisualState.Degraded =>
                $"检测到 XIAO 进程（{(uxPlayPid.HasValue ? $"UxPlay #{uxPlayPid}" : $"管理进程 #{supervisorPid}")}），但监控 :{activePort} 未响应；可重启或关闭清理。",
            _ => BuildStoppedSummary(activePort, autoPort, stalePidNote, portConflictOwner)
        };
    }

    private static string BuildStoppedSummary(
        int configuredPort,
        bool autoPort,
        string? stalePidNote,
        string? portConflictOwner)
    {
        var hints = new List<string>();
        if (!string.IsNullOrWhiteSpace(portConflictOwner))
        {
            hints.Add(autoPort
                ? $"端口 {configuredPort} 已被 {portConflictOwner} 占用，启动时将自动探测空闲端口。"
                : $"端口 {configuredPort} 已被 {portConflictOwner} 占用，请更换端口或勾选自动探测。");
        }
        else
        {
            hints.Add($"点击「启动服务」开启 AirPlay 接收与 :{configuredPort} 监控。");
        }

        if (!string.IsNullOrWhiteSpace(stalePidNote))
        {
            hints.Add(stalePidNote);
        }

        return string.Join(" ", hints);
    }

    private PidFileData ReadPidFile()
    {
        try
        {
            if (!File.Exists(Manifest.PidFilePath))
            {
                return new PidFileData(false, null, null, null, null);
            }

            string json = File.ReadAllText(Manifest.PidFilePath, Encoding.UTF8);
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;

            int? pid = root.TryGetProperty("pid", out var pidEl) && pidEl.TryGetInt32(out int p) ? p : null;

            DateTime? pidStartUtc = null;
            if (root.TryGetProperty("pid_start_utc", out var startEl)
                && startEl.ValueKind == JsonValueKind.String
                && DateTimeOffset.TryParse(startEl.GetString(), out var dto))
            {
                pidStartUtc = dto.UtcDateTime;
            }

            string? name = root.TryGetProperty("name", out var nameEl) && nameEl.ValueKind == JsonValueKind.String
                ? nameEl.GetString()
                : null;

            int? monitorPort = root.TryGetProperty("monitor_port", out var portEl) && portEl.TryGetInt32(out int mp) && DeployManifest.IsValidPort(mp)
                ? mp
                : null;

            return new PidFileData(true, pid, pidStartUtc, name, monitorPort);
        }
        catch
        {
            return new PidFileData(File.Exists(Manifest.PidFilePath), null, null, null, null);
        }
    }

    private static bool IsAnyProcessRunning(string processName)
    {
        Process[] processes = Process.GetProcessesByName(processName);
        try
        {
            return processes.Length > 0;
        }
        finally
        {
            foreach (var p in processes)
            {
                p.Dispose();
            }
        }
    }

    private static (string? Ip, string? AdapterName) DetectPrimaryLanIpv4()
    {
        try
        {
            string? fallbackIp = null;
            string? fallbackName = null;

            foreach (var nic in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (nic.OperationalStatus != OperationalStatus.Up)
                {
                    continue;
                }

                if (nic.NetworkInterfaceType is not (NetworkInterfaceType.Ethernet or NetworkInterfaceType.Wireless80211))
                {
                    continue;
                }

                string combined = $"{nic.Name} {nic.Description}";
                bool isExcluded = ExcludedAdapterKeywords.Any(
                    kw => combined.Contains(kw, StringComparison.OrdinalIgnoreCase));
                if (isExcluded)
                {
                    continue;
                }

                var ipProps = nic.GetIPProperties();
                var unicastV4 = ipProps.UnicastAddresses
                    .Where(u => u.Address.AddressFamily == AddressFamily.InterNetwork)
                    .Select(u => u.Address.ToString())
                    .FirstOrDefault(ip => !ip.StartsWith("169.254.", StringComparison.Ordinal) && ip != "127.0.0.1");

                if (string.IsNullOrWhiteSpace(unicastV4))
                {
                    continue;
                }

                bool hasGateway = ipProps.GatewayAddresses.Any(g =>
                    g.Address.AddressFamily == AddressFamily.InterNetwork &&
                    !g.Address.Equals(System.Net.IPAddress.Any));

                if (hasGateway)
                {
                    return (unicastV4, nic.Name);
                }

                if (fallbackIp is null)
                {
                    fallbackIp = unicastV4;
                    fallbackName = nic.Name;
                }
            }

            return (fallbackIp, fallbackName);
        }
        catch
        {
            return (null, null);
        }
    }

    private static async Task<HealthCheckResult> QueryHealthAsync(int port, CancellationToken ct)
    {
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeoutCts.CancelAfter(TimeSpan.FromMilliseconds(1200));

        try
        {
            string url = $"http://127.0.0.1:{port}/api/health";
            using var resp = await SharedHttpClient.GetAsync(url, timeoutCts.Token).ConfigureAwait(false);
            if (!resp.IsSuccessStatusCode)
            {
                return new HealthCheckResult(false, null, null, null);
            }

            string json = await resp.Content.ReadAsStringAsync(timeoutCts.Token).ConfigureAwait(false);
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;

            bool ok = root.TryGetProperty("ok", out var okEl) && okEl.ValueKind == JsonValueKind.True;
            bool hasAirplay = root.TryGetProperty("airplay", out var airplayEl) && airplayEl.ValueKind == JsonValueKind.Object;
            bool hasXiaoSection =
                (root.TryGetProperty("monitor", out var monEl) && monEl.ValueKind == JsonValueKind.Object)
                || (root.TryGetProperty("intervention", out var intEl) && intEl.ValueKind == JsonValueKind.Object);

            if (!ok || !hasAirplay || !hasXiaoSection)
            {
                return new HealthCheckResult(false, null, null, null);
            }

            string? status = null;
            double? frameAge = null;
            int? uxPid = null;

            if (airplayEl.TryGetProperty("status", out var stEl) && stEl.ValueKind == JsonValueKind.String)
            {
                status = stEl.GetString();
            }

            if (airplayEl.TryGetProperty("frame_age_sec", out var ageEl) && ageEl.ValueKind == JsonValueKind.Number)
            {
                frameAge = ageEl.GetDouble();
            }

            if (airplayEl.TryGetProperty("supervisor", out var supEl) && supEl.ValueKind == JsonValueKind.Object)
            {
                if (supEl.TryGetProperty("pid", out var spEl) && spEl.TryGetInt32(out int sp))
                {
                    uxPid = sp;
                }
            }

            return new HealthCheckResult(true, status, frameAge, uxPid);
        }
        catch
        {
            return new HealthCheckResult(false, null, null, null);
        }
    }

    private sealed record PidFileData(
        bool Exists,
        int? SupervisorPid,
        DateTime? PidStartUtc,
        string? Name,
        int? MonitorPort);

    private sealed record HealthCheckResult(
        bool IsXiaoService,
        string? AirPlayStatus,
        double? FrameAgeSec,
        int? UxPlayPid);
}
