using System.IO;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace XiaoAirPlayControl;

public sealed record AppVersionInfo(
    string DisplayVersion,
    string FileVersion,
    string Branch,
    string Commit,
    string? BuiltAt);

public sealed record UserRuntimeConfig(
    int MonitorPort,
    bool AutoPort,
    int PortRangeStart,
    int PortRangeEnd,
    string? AirPlayName);

public sealed class DeployManifest
{
    private const int FallbackPort = 8768;
    private const int FallbackRangeEnd = 8799;

    public string BaseDir { get; }
    public string ToggleScriptPath { get; }
    public string RuntimeDir { get; }
    public string PidFilePath => Path.Combine(RuntimeDir, "headless_airplay.pid");
    public string RuntimeLogPath => Path.Combine(RuntimeDir, "headless_airplay.log");
    public string UserConfigPath => Path.Combine(RuntimeDir, "config.json");
    public int DefaultMonitorPort { get; }
    public bool DefaultAutoPort { get; }
    public int DefaultPortRangeStart { get; }
    public int DefaultPortRangeEnd { get; }
    public AppVersionInfo VersionInfo { get; }

    private DeployManifest(
        string baseDir,
        string toggleScriptPath,
        string runtimeDir,
        int defaultMonitorPort,
        bool defaultAutoPort,
        int defaultPortRangeStart,
        int defaultPortRangeEnd,
        AppVersionInfo versionInfo)
    {
        BaseDir = baseDir;
        ToggleScriptPath = toggleScriptPath;
        RuntimeDir = runtimeDir;
        DefaultMonitorPort = defaultMonitorPort;
        DefaultAutoPort = defaultAutoPort;
        DefaultPortRangeStart = defaultPortRangeStart;
        DefaultPortRangeEnd = defaultPortRangeEnd;
        VersionInfo = versionInfo;
    }

    public static DeployManifest Load()
    {
        string baseDir = AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        string manifestPath = Path.Combine(baseDir, "deploy.json");

        string? toggleFromManifest = null;
        string? runtimeFromManifest = null;
        int defaultPort = FallbackPort;
        bool defaultAuto = true;
        int rangeStart = FallbackPort;
        int rangeEnd = FallbackRangeEnd;
        string? manifestVersion = null;
        string? manifestFileVersion = null;
        string branch = "dev";
        string commit = "local";
        string? builtAt = null;

        if (File.Exists(manifestPath))
        {
            try
            {
                string raw = File.ReadAllText(manifestPath, Encoding.UTF8);
                using var doc = JsonDocument.Parse(raw);
                var root = doc.RootElement;

                toggleFromManifest = TryGetString(root, "toggle_script");
                runtimeFromManifest = TryGetString(root, "runtime_dir");

                if (root.TryGetProperty("default_monitor_port", out var pEl) && pEl.TryGetInt32(out int p) && IsValidPort(p))
                {
                    defaultPort = p;
                }
                if (root.TryGetProperty("auto_port", out var aEl) && (aEl.ValueKind is JsonValueKind.True or JsonValueKind.False))
                {
                    defaultAuto = aEl.GetBoolean();
                }
                if (root.TryGetProperty("port_range_start", out var rsEl) && rsEl.TryGetInt32(out int rs) && IsValidPort(rs))
                {
                    rangeStart = rs;
                }
                if (root.TryGetProperty("port_range_end", out var reEl) && reEl.TryGetInt32(out int re) && IsValidPort(re))
                {
                    rangeEnd = re;
                }

                manifestVersion = TryGetString(root, "version");
                manifestFileVersion = TryGetString(root, "file_version");
                branch = TryGetString(root, "git_branch") ?? branch;
                commit = TryGetString(root, "git_commit") ?? commit;
                builtAt = TryGetString(root, "built_at");
            }
            catch
            {
                // Ignore malformed deploy.json and fall back cleanly.
            }
        }

        string togglePath = ResolveTogglePath(baseDir, toggleFromManifest);
        string runtimeDir = ResolveRuntimeDir(runtimeFromManifest);

        if (rangeEnd < rangeStart)
        {
            rangeEnd = Math.Min(65535, rangeStart + 31);
        }

        var asm = typeof(DeployManifest).Assembly;
        string asmInfoVer = asm.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion
            ?? manifestVersion
            ?? $"v1.2.0-{DateTime.Now:yyyyMMdd}.local";
        string asmFileVer = asm.GetCustomAttribute<AssemblyFileVersionAttribute>()?.Version
            ?? manifestFileVersion
            ?? "1.2.0.0";

        var versionInfo = new AppVersionInfo(
            DisplayVersion: string.IsNullOrWhiteSpace(manifestVersion) ? asmInfoVer : manifestVersion,
            FileVersion: asmFileVer,
            Branch: branch,
            Commit: commit,
            BuiltAt: builtAt);

        return new DeployManifest(
            baseDir,
            togglePath,
            runtimeDir,
            defaultPort,
            defaultAuto,
            rangeStart,
            rangeEnd,
            versionInfo);
    }

    public UserRuntimeConfig LoadUserConfig()
    {
        int port = DefaultMonitorPort;
        bool autoPort = DefaultAutoPort;
        int rangeStart = DefaultPortRangeStart;
        int rangeEnd = DefaultPortRangeEnd;
        string? airPlayName = null;

        if (File.Exists(UserConfigPath))
        {
            try
            {
                string raw = File.ReadAllText(UserConfigPath, Encoding.UTF8);
                using var doc = JsonDocument.Parse(raw);
                var root = doc.RootElement;

                if (root.TryGetProperty("monitor_port", out var pEl) && pEl.TryGetInt32(out int p) && IsValidPort(p))
                {
                    port = p;
                }
                if (root.TryGetProperty("auto_port", out var aEl) && (aEl.ValueKind is JsonValueKind.True or JsonValueKind.False))
                {
                    autoPort = aEl.GetBoolean();
                }
                if (root.TryGetProperty("port_range_start", out var rsEl) && rsEl.TryGetInt32(out int rs) && IsValidPort(rs))
                {
                    rangeStart = rs;
                }
                if (root.TryGetProperty("port_range_end", out var reEl) && reEl.TryGetInt32(out int re) && IsValidPort(re))
                {
                    rangeEnd = re;
                }
                airPlayName = TryGetString(root, "airplay_name");
            }
            catch
            {
                // Keep defaults on parse error.
            }
        }

        if (rangeEnd < rangeStart)
        {
            rangeEnd = Math.Min(65535, rangeStart + 31);
        }

        return new UserRuntimeConfig(port, autoPort, rangeStart, rangeEnd, airPlayName);
    }

    public void SavePortSettings(int monitorPort, bool autoPort, int portRangeStart, int portRangeEnd)
    {
        if (!IsValidPort(monitorPort))
        {
            throw new ArgumentOutOfRangeException(nameof(monitorPort), "端口范围必须为 1024~65535。");
        }

        Directory.CreateDirectory(RuntimeDir);
        JsonObject rootObj = new();

        if (File.Exists(UserConfigPath))
        {
            try
            {
                string existing = File.ReadAllText(UserConfigPath, Encoding.UTF8);
                if (JsonNode.Parse(existing) is JsonObject parsedObj)
                {
                    rootObj = parsedObj;
                }
            }
            catch
            {
                rootObj = new JsonObject();
            }
        }

        rootObj["monitor_port"] = monitorPort;
        rootObj["auto_port"] = autoPort;
        rootObj["port_range_start"] = portRangeStart;
        rootObj["port_range_end"] = Math.Max(portRangeStart, portRangeEnd);

        var options = new JsonSerializerOptions { WriteIndented = true };
        File.WriteAllText(UserConfigPath, rootObj.ToJsonString(options) + Environment.NewLine, new UTF8Encoding(false));
    }

    public static bool IsValidPort(int port) => port is >= 1024 and <= 65535;

    private static string ResolveTogglePath(string baseDir, string? manifestToggle)
    {
        var candidates = new List<string>();
        if (!string.IsNullOrWhiteSpace(manifestToggle))
        {
            candidates.Add(Path.IsPathRooted(manifestToggle)
                ? manifestToggle
                : Path.Combine(baseDir, manifestToggle));
        }
        candidates.Add(Path.Combine(baseDir, "Toggle-XiaoAirPlay.ps1"));
        candidates.Add(Path.Combine(baseDir, "scripts", "Toggle-XiaoAirPlay.ps1"));

        foreach (string c in candidates)
        {
            if (File.Exists(c))
            {
                return Path.GetFullPath(c);
            }
        }

        return candidates[0];
    }

    private static string ResolveRuntimeDir(string? manifestRuntimeDir)
    {
        string? envDir = Environment.GetEnvironmentVariable("XIAO_RUNTIME_DIR");
        if (!string.IsNullOrWhiteSpace(envDir))
        {
            return envDir.Trim();
        }
        if (!string.IsNullOrWhiteSpace(manifestRuntimeDir))
        {
            return manifestRuntimeDir.Trim();
        }
        string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        return Path.Combine(localAppData, "XiaoAirPlay", "runtime");
    }

    private static string? TryGetString(JsonElement root, string name)
    {
        return root.TryGetProperty(name, out var el) && el.ValueKind == JsonValueKind.String
            ? el.GetString()
            : null;
    }
}
