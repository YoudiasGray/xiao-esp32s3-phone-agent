using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace XiaoAirPlayControl;

public partial class MainWindow : Window
{
    private readonly AirPlayServiceClient _client = new();
    private readonly DispatcherTimer _pollTimer;
    private readonly DispatcherTimer _busyElapsedTimer;

    private bool _isTransitioning;
    private bool _isPolling;
    private ServiceAction _activeAction;
    private int _busyElapsedSec;
    private string _activeMonitorUrl = "http://127.0.0.1:8768/";
    private string _activeLanMonitorUrl = "http://127.0.0.1:8768/";
    private UserRuntimeConfig _loadedConfig;

    private static readonly Brush GreenBrush = CreateFrozenBrush("#22C55E");
    private static readonly Brush AmberBrush = CreateFrozenBrush("#F59E0B");
    private static readonly Brush RedBrush = CreateFrozenBrush("#EF4444");
    private static readonly Brush CyanBrush = CreateFrozenBrush("#38BDF8");
    private static readonly Brush SlateBrush = CreateFrozenBrush("#64748B");
    private static readonly Brush MutedTextBrush = CreateFrozenBrush("#94A3B8");
    private static readonly Brush GreenBgBrush = CreateFrozenBrush("#122B1E");
    private static readonly Brush GreenBorderBrush = CreateFrozenBrush("#166534");
    private static readonly Brush AmberBgBrush = CreateFrozenBrush("#2B2110");
    private static readonly Brush AmberBorderBrush = CreateFrozenBrush("#92400E");
    private static readonly Brush RedBgBrush = CreateFrozenBrush("#2B1418");
    private static readonly Brush RedBorderBrush = CreateFrozenBrush("#991B1B");
    private static readonly Brush CyanBgBrush = CreateFrozenBrush("#0C223B");
    private static readonly Brush CyanBorderBrush = CreateFrozenBrush("#0369A1");
    private static readonly Brush DefaultBadgeBg = CreateFrozenBrush("#1E293B");
    private static readonly Brush DefaultBadgeBorder = CreateFrozenBrush("#334155");

    public MainWindow()
    {
        InitializeComponent();

        var ver = _client.Manifest.VersionInfo;
        Title = $"XIAO 镜像服务 ({ver.DisplayVersion})";
        VersionBadgeText.Text = $"{ver.DisplayVersion} · {ver.Branch}";
        FooterBuildText.Text = $"构建 {ver.FileVersion}";

        _loadedConfig = _client.LoadUserConfig();
        PortTextBox.Text = _loadedConfig.MonitorPort.ToString();
        AutoPortCheckBox.IsChecked = _loadedConfig.AutoPort;

        _pollTimer = new DispatcherTimer
        {
            Interval = TimeSpan.FromSeconds(2)
        };
        _pollTimer.Tick += async (_, _) => await RefreshStatusAsync();

        _busyElapsedTimer = new DispatcherTimer
        {
            Interval = TimeSpan.FromSeconds(1)
        };
        _busyElapsedTimer.Tick += BusyElapsedTimer_Tick;

        PreviewKeyDown += MainWindow_PreviewKeyDown;
        Loaded += async (_, _) =>
        {
            await RefreshStatusAsync();
            _pollTimer.Start();
        };
        Closed += (_, _) =>
        {
            _pollTimer.Stop();
            _busyElapsedTimer.Stop();
        };
    }

    public void BringToFrontAndRefresh()
    {
        if (WindowState == WindowState.Minimized)
        {
            WindowState = WindowState.Normal;
        }

        Activate();
        Topmost = true;
        Topmost = false;
        Focus();

        _ = RefreshStatusAsync();
    }

    private void MainWindow_PreviewKeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Escape && !PortTextBox.IsKeyboardFocused)
        {
            Close();
        }
    }

    private void BusyElapsedTimer_Tick(object? sender, EventArgs e)
    {
        _busyElapsedSec++;
        UpdateBusyText();
    }

    private void UpdateBusyText()
    {
        BusyText.Text = _activeAction switch
        {
            ServiceAction.Start => $"正在启动服务，通常需要 10~20 秒… ({_busyElapsedSec}s)",
            ServiceAction.Restart => $"正在重启服务并重新绑定端口… ({_busyElapsedSec}s)",
            ServiceAction.Stop => $"正在停止服务并清理进程… ({_busyElapsedSec}s)",
            _ => $"正在处理… ({_busyElapsedSec}s)"
        };
    }

    private bool TryCommitPortSettings(out int port, out bool autoPort)
    {
        autoPort = AutoPortCheckBox.IsChecked != false;
        string raw = PortTextBox.Text.Trim();
        if (!int.TryParse(raw, out port) || !DeployManifest.IsValidPort(port))
        {
            ErrorTextBox.Text = "监控端口必须是 1024~65535 之间的整数。";
            ErrorBanner.Visibility = Visibility.Visible;
            return false;
        }

        try
        {
            int rangeStart = _loadedConfig.PortRangeStart;
            int rangeEnd = Math.Max(_loadedConfig.PortRangeEnd, port + 31);
            if (rangeEnd > 65535)
            {
                rangeEnd = 65535;
            }
            _client.SavePortSettings(port, autoPort, rangeStart, rangeEnd);
            _loadedConfig = _loadedConfig with
            {
                MonitorPort = port,
                AutoPort = autoPort,
                PortRangeEnd = rangeEnd
            };
            return true;
        }
        catch (Exception ex)
        {
            ErrorTextBox.Text = $"保存端口配置失败：{ex.Message}";
            ErrorBanner.Visibility = Visibility.Visible;
            return false;
        }
    }

    private void PortTextBox_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter)
        {
            Keyboard.ClearFocus();
            if (TryCommitPortSettings(out _, out _))
            {
                ErrorBanner.Visibility = Visibility.Collapsed;
                _ = RefreshStatusAsync();
            }
        }
    }

    private void PortSetting_Changed(object sender, RoutedEventArgs e)
    {
        if (!IsLoaded || _isTransitioning)
        {
            return;
        }

        if (TryCommitPortSettings(out _, out _))
        {
            ErrorBanner.Visibility = Visibility.Collapsed;
            _ = RefreshStatusAsync();
        }
    }

    private async Task RefreshStatusAsync()
    {
        if (_isTransitioning || _isPolling)
        {
            return;
        }

        _isPolling = true;
        try
        {
            AirPlayStatusSnapshot snapshot = await _client.QueryStatusAsync();
            if (!_isTransitioning)
            {
                ApplySnapshot(snapshot);
            }
        }
        finally
        {
            _isPolling = false;
        }
    }

    private void ApplySnapshot(AirPlayStatusSnapshot snapshot)
    {
        _activeMonitorUrl = snapshot.MonitorUrl;
        AirPlayNameText.Text = snapshot.AirPlayName;

        if (!PortTextBox.IsKeyboardFocused)
        {
            PortTextBox.Text = snapshot.ConfiguredPort.ToString();
        }
        AutoPortCheckBox.IsChecked = snapshot.AutoPort;

        if (snapshot.State is ServiceVisualState.RunningLive or ServiceVisualState.RunningWaiting)
        {
            if (snapshot.ActivePort != snapshot.ConfiguredPort)
            {
                PortHintText.Text = $"运行中 :{snapshot.ActivePort}（已避开占用）";
                PortHintText.Foreground = CyanBrush;
            }
            else
            {
                PortHintText.Text = $"运行中 :{snapshot.ActivePort}";
                PortHintText.Foreground = GreenBrush;
            }
        }
        else if (!string.IsNullOrWhiteSpace(snapshot.PortConflictOwner))
        {
            PortHintText.Text = $"占用: {snapshot.PortConflictOwner}";
            PortHintText.Foreground = AmberBrush;
        }
        else
        {
            PortHintText.Text = "端口空闲";
            PortHintText.Foreground = MutedTextBrush;
        }

        if (!string.IsNullOrWhiteSpace(snapshot.LanIp))
        {
            LanInfoText.Text = string.IsNullOrWhiteSpace(snapshot.LanAdapterName)
                ? snapshot.LanIp
                : $"{snapshot.LanIp} ({snapshot.LanAdapterName})";
            _activeLanMonitorUrl = $"http://{snapshot.LanIp}:{snapshot.ActivePort}/";
        }
        else
        {
            LanInfoText.Text = "未检测到局域网";
            _activeLanMonitorUrl = snapshot.MonitorUrl;
        }

        LanMonitorLinkRun.Text = _activeLanMonitorUrl;

        BonjourStatusText.Text = snapshot.BonjourRunning ? "运行中" : "未运行";
        BonjourStatusText.Foreground = snapshot.BonjourRunning ? GreenBrush : RedBrush;

        if (snapshot.UxPlayPid.HasValue || snapshot.SupervisorPid.HasValue || snapshot.MonitorReachable)
        {
            var parts = new List<string>();
            if (snapshot.UxPlayPid.HasValue)
            {
                parts.Add($"UxPlay #{snapshot.UxPlayPid.Value}");
            }
            else if (snapshot.SupervisorPid.HasValue)
            {
                parts.Add($"管理进程 #{snapshot.SupervisorPid.Value}");
            }

            parts.Add(snapshot.MonitorReachable
                ? $"监控 :{snapshot.ActivePort} 正常"
                : $"监控 :{snapshot.ActivePort} 未响应");
            ProcessStatusText.Text = string.Join(" · ", parts);
        }
        else if (snapshot.HasStalePidFile && !string.IsNullOrWhiteSpace(snapshot.StalePidNote))
        {
            ProcessStatusText.Text = $"无运行进程（{snapshot.StalePidNote}）";
        }
        else
        {
            ProcessStatusText.Text = "无运行进程";
        }

        OpenMonitorButton.IsEnabled = snapshot.MonitorReachable;

        switch (snapshot.State)
        {
            case ServiceVisualState.RunningLive:
                StatusBadgeText.Text = "投屏中";
                StatusBadgeText.Foreground = GreenBrush;
                StatusBadgeBorder.Background = GreenBgBrush;
                StatusBadgeBorder.BorderBrush = GreenBorderBrush;
                StatusDot.Fill = GreenBrush;
                StatusHeadlineText.Text = "服务运行中（正在投屏）";
                StartServiceButton.IsEnabled = false;
                RestartServiceButton.IsEnabled = true;
                StopServiceButton.IsEnabled = true;
                break;

            case ServiceVisualState.RunningWaiting:
                StatusBadgeText.Text = "等待投屏";
                StatusBadgeText.Foreground = GreenBrush;
                StatusBadgeBorder.Background = GreenBgBrush;
                StatusBadgeBorder.BorderBrush = GreenBorderBrush;
                StatusDot.Fill = GreenBrush;
                StatusHeadlineText.Text = "服务运行中（等待手机连接）";
                StartServiceButton.IsEnabled = false;
                RestartServiceButton.IsEnabled = true;
                StopServiceButton.IsEnabled = true;
                break;

            case ServiceVisualState.Degraded:
                StatusBadgeText.Text = "状态异常";
                StatusBadgeText.Foreground = AmberBrush;
                StatusBadgeBorder.Background = AmberBgBrush;
                StatusBadgeBorder.BorderBrush = AmberBorderBrush;
                StatusDot.Fill = AmberBrush;
                StatusHeadlineText.Text = "部分进程残留";
                StartServiceButton.IsEnabled = false;
                RestartServiceButton.IsEnabled = true;
                StopServiceButton.IsEnabled = true;
                break;

            default:
                StatusBadgeText.Text = "已停止";
                StatusBadgeText.Foreground = MutedTextBrush;
                StatusBadgeBorder.Background = DefaultBadgeBg;
                StatusBadgeBorder.BorderBrush = DefaultBadgeBorder;
                StatusDot.Fill = SlateBrush;
                StatusHeadlineText.Text = "服务已停止";
                StartServiceButton.IsEnabled = true;
                RestartServiceButton.IsEnabled = false;
                StopServiceButton.IsEnabled = false;
                break;
        }

        StatusSubtitleText.Text = snapshot.DetailSummary;
    }

    private async void StartServiceButton_Click(object sender, RoutedEventArgs e)
    {
        if (_isTransitioning)
        {
            return;
        }

        await ExecuteTransitionAsync(ServiceAction.Start);
    }

    private async void RestartServiceButton_Click(object sender, RoutedEventArgs e)
    {
        if (_isTransitioning)
        {
            return;
        }

        await ExecuteTransitionAsync(ServiceAction.Restart);
    }

    private async void StopServiceButton_Click(object sender, RoutedEventArgs e)
    {
        if (_isTransitioning)
        {
            return;
        }

        await ExecuteTransitionAsync(ServiceAction.Stop);
    }

    private async Task ExecuteTransitionAsync(ServiceAction action)
    {
        int port = _loadedConfig.MonitorPort;
        bool autoPort = _loadedConfig.AutoPort;

        if (action is ServiceAction.Start or ServiceAction.Restart)
        {
            if (!TryCommitPortSettings(out port, out autoPort))
            {
                return;
            }
        }

        _isTransitioning = true;
        _activeAction = action;
        _busyElapsedSec = 0;

        StartServiceButton.IsEnabled = false;
        RestartServiceButton.IsEnabled = false;
        StopServiceButton.IsEnabled = false;
        PortTextBox.IsEnabled = false;
        AutoPortCheckBox.IsEnabled = false;
        RefreshButton.IsEnabled = false;
        ErrorBanner.Visibility = Visibility.Collapsed;
        ErrorTextBox.Text = string.Empty;

        StatusBadgeText.Text = action switch
        {
            ServiceAction.Start => "启动中…",
            ServiceAction.Restart => "重启中…",
            _ => "停止中…"
        };
        StatusBadgeText.Foreground = CyanBrush;
        StatusBadgeBorder.Background = CyanBgBrush;
        StatusBadgeBorder.BorderBrush = CyanBorderBrush;
        StatusDot.Fill = CyanBrush;
        StatusHeadlineText.Text = action switch
        {
            ServiceAction.Start => "正在启动 XIAO 镜像服务…",
            ServiceAction.Restart => "正在重启 XIAO 镜像服务…",
            _ => "正在关闭 XIAO 镜像服务…"
        };
        StatusSubtitleText.Text = action switch
        {
            ServiceAction.Start => "正在拉起后台监控台与 UxPlay 接收器，请勿重复操作",
            ServiceAction.Restart => "正在停止旧进程、探测端口并重新启动服务",
            _ => "正在安全关闭 UxPlay 与后台监控进程"
        };

        UpdateBusyText();
        BusyBanner.Visibility = Visibility.Visible;
        _busyElapsedTimer.Start();

        try
        {
            int rangeStart = _loadedConfig.PortRangeStart;
            int rangeEnd = Math.Max(_loadedConfig.PortRangeEnd, port + 31);
            var (success, message) = await _client.RunActionAsync(
                action,
                port,
                autoPort,
                rangeStart,
                Math.Min(65535, rangeEnd));
            if (!success)
            {
                ErrorTextBox.Text = message;
                ErrorBanner.Visibility = Visibility.Visible;
            }
        }
        finally
        {
            _busyElapsedTimer.Stop();
            BusyBanner.Visibility = Visibility.Collapsed;
            PortTextBox.IsEnabled = true;
            AutoPortCheckBox.IsEnabled = true;
            RefreshButton.IsEnabled = true;
            _isTransitioning = false;
        }

        await RefreshStatusAsync();
    }

    private void OpenMonitorButton_Click(object sender, RoutedEventArgs e)
    {
        OpenTarget(_activeMonitorUrl);
    }

    private void LanMonitorLink_Click(object sender, RoutedEventArgs e)
    {
        OpenTarget(_activeLanMonitorUrl);
    }

    private void OpenLogButton_Click(object sender, RoutedEventArgs e)
    {
        string logPath = _client.Manifest.RuntimeLogPath;
        string runtimeDir = _client.Manifest.RuntimeDir;
        if (File.Exists(logPath))
        {
            OpenTarget(logPath);
        }
        else if (Directory.Exists(runtimeDir))
        {
            OpenTarget(runtimeDir);
        }
        else
        {
            ErrorTextBox.Text = $"日志目录不存在：{runtimeDir}";
            ErrorBanner.Visibility = Visibility.Visible;
        }
    }

    private async void RefreshButton_Click(object sender, RoutedEventArgs e)
    {
        await RefreshStatusAsync();
    }

    private void CloseButton_Click(object sender, RoutedEventArgs e)
    {
        Close();
    }

    private void OpenTarget(string target)
    {
        try
        {
            Process.Start(new ProcessStartInfo
            {
                FileName = target,
                UseShellExecute = true
            });
        }
        catch (Exception ex)
        {
            ErrorTextBox.Text = $"无法打开 {target}：{ex.Message}";
            ErrorBanner.Visibility = Visibility.Visible;
        }
    }

    private static SolidColorBrush CreateFrozenBrush(string hex)
    {
        var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(hex)!;
        brush.Freeze();
        return brush;
    }
}
