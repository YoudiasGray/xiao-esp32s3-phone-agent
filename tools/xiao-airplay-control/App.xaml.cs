using System.Threading;
using System.Windows;
using System.Windows.Threading;

namespace XiaoAirPlayControl;

public partial class App : Application
{
    private const string MutexName = @"Local\XiaoAirPlayControl_SingleInstance";
    private const string ActivateEventName = @"Local\XiaoAirPlayControl_Activate";

    private Mutex? _instanceMutex;
    private EventWaitHandle? _activateEvent;
    private ManualResetEventSlim? _shutdownEvent;
    private Thread? _activationListenerThread;
    private MainWindow? _mainWindow;

    public App()
    {
        DispatcherUnhandledException += App_DispatcherUnhandledException;
    }

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        _instanceMutex = new Mutex(initiallyOwned: true, MutexName, out bool createdNew);
        if (!createdNew)
        {
            if (EventWaitHandle.TryOpenExisting(ActivateEventName, out var existingEvent))
            {
                using (existingEvent)
                {
                    existingEvent.Set();
                }
            }

            _instanceMutex.Dispose();
            _instanceMutex = null;
            Shutdown(0);
            return;
        }

        _activateEvent = new EventWaitHandle(false, EventResetMode.AutoReset, ActivateEventName);
        _shutdownEvent = new ManualResetEventSlim(false);

        _mainWindow = new MainWindow();
        MainWindow = _mainWindow;
        _mainWindow.Show();

        _activationListenerThread = new Thread(ListenForActivation)
        {
            IsBackground = true,
            Name = "XiaoAirPlayActivationListener"
        };
        _activationListenerThread.Start();
    }

    private void App_DispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        MessageBox.Show(
            $"界面发生未预期错误：{e.Exception.Message}",
            "XIAO 镜像服务",
            MessageBoxButton.OK,
            MessageBoxImage.Error);
        e.Handled = true;
    }

    private void ListenForActivation()
    {
        if (_activateEvent is null || _shutdownEvent is null)
        {
            return;
        }

        var handles = new WaitHandle[] { _activateEvent, _shutdownEvent.WaitHandle };
        while (true)
        {
            int idx = WaitHandle.WaitAny(handles);
            if (idx == 1)
            {
                break;
            }

            Dispatcher.BeginInvoke(() => _mainWindow?.BringToFrontAndRefresh());
        }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        try
        {
            _shutdownEvent?.Set();
            _activationListenerThread?.Join(500);
        }
        catch
        {
            // Ignore shutdown cleanup exceptions.
        }
        finally
        {
            _shutdownEvent?.Dispose();
            _activateEvent?.Dispose();
            if (_instanceMutex is not null)
            {
                try
                {
                    _instanceMutex.ReleaseMutex();
                }
                catch
                {
                    // Ignore if not owned.
                }
                _instanceMutex.Dispose();
            }
        }

        base.OnExit(e);
    }
}
