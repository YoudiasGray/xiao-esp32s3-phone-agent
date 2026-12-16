using System.Diagnostics;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

namespace XiaoAirPlayControl;

public sealed record VerifiedProcessInfo(
    int Pid,
    string ProcessName,
    string CommandLine,
    int? ParentPid,
    DateTime? StartTimeUtc,
    int? MonitorPort);

public sealed record PortOwnerInfo(
    int Pid,
    string ProcessName);

internal static partial class ProcessIdentity
{
    private const int ProcessQueryLimitedInformation = 0x1000;
    private const int ProcessVmRead = 0x0010;
    private const int ProcessBasicInformationClass = 0;
    private const int AfInet = 2;
    private const int TcpTableOwnerPidListener = 3;

    [GeneratedRegex(@"--monitor-port(?:=|\s+)(\d+)", RegexOptions.Compiled)]
    private static partial Regex MonitorPortRegex();

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_BASIC_INFORMATION
    {
        public IntPtr Reserved1;
        public IntPtr PebBaseAddress;
        public IntPtr Reserved2_0;
        public IntPtr Reserved2_1;
        public IntPtr UniqueProcessId;
        public IntPtr InheritedFromUniqueProcessId;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct UNICODE_STRING_64
    {
        public ushort Length;
        public ushort MaximumLength;
        public uint Padding;
        public ulong Buffer;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MIB_TCPROW_OWNER_PID
    {
        public uint dwState;
        public uint dwLocalAddr;
        public uint dwLocalPort;
        public uint dwRemoteAddr;
        public uint dwRemotePort;
        public uint dwOwningPid;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(int dwDesiredAccess, bool bInheritHandle, int dwProcessId);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool ReadProcessMemory(
        IntPtr hProcess,
        IntPtr lpBaseAddress,
        [Out] byte[] lpBuffer,
        int dwSize,
        out IntPtr lpNumberOfBytesRead);

    [DllImport("ntdll.dll")]
    private static extern int NtQueryInformationProcess(
        IntPtr processHandle,
        int processInformationClass,
        ref PROCESS_BASIC_INFORMATION processInformation,
        int processInformationLength,
        out int returnLength);

    [DllImport("iphlpapi.dll", SetLastError = true)]
    private static extern uint GetExtendedTcpTable(
        IntPtr pTcpTable,
        ref int pdwSize,
        bool bOrder,
        int ulAf,
        int tableClass,
        uint reserved);

    public static List<VerifiedProcessInfo> FindVerifiedSupervisors()
    {
        var results = new List<VerifiedProcessInfo>();
        foreach (string procName in new[] { "python", "pythonw" })
        {
            Process[] procs = Process.GetProcessesByName(procName);
            foreach (var proc in procs)
            {
                try
                {
                    if (proc.HasExited)
                    {
                        continue;
                    }

                    var details = InspectProcess(proc);
                    if (details is null)
                    {
                        continue;
                    }

                    if (details.CommandLine.Contains("xiao_airplay_launcher.py", StringComparison.OrdinalIgnoreCase)
                        || details.CommandLine.Contains("vision.headless_airplay", StringComparison.OrdinalIgnoreCase))
                    {
                        results.Add(details);
                    }
                }
                catch
                {
                    // Ignore transient or access-denied processes.
                }
                finally
                {
                    proc.Dispose();
                }
            }
        }
        return results;
    }

    public static List<VerifiedProcessInfo> FindVerifiedUxPlayProcesses(
        string airPlayName,
        IReadOnlySet<int> supervisorPids)
    {
        var results = new List<VerifiedProcessInfo>();
        Process[] procs = Process.GetProcessesByName("uxplay");
        foreach (var proc in procs)
        {
            try
            {
                if (proc.HasExited)
                {
                    continue;
                }

                var details = InspectProcess(proc);
                if (details is null)
                {
                    continue;
                }

                bool parentMatch = details.ParentPid.HasValue && supervisorPids.Contains(details.ParentPid.Value);
                bool nameMatch = !string.IsNullOrWhiteSpace(airPlayName)
                    && details.CommandLine.Contains(airPlayName, StringComparison.OrdinalIgnoreCase);

                if (parentMatch || nameMatch)
                {
                    results.Add(details);
                }
            }
            catch
            {
                // Ignore transient processes.
            }
            finally
            {
                proc.Dispose();
            }
        }
        return results;
    }

    public static string? TryGetProcessName(int pid)
    {
        try
        {
            using var proc = Process.GetProcessById(pid);
            if (proc.HasExited)
            {
                return null;
            }
            return proc.ProcessName;
        }
        catch
        {
            return null;
        }
    }

    public static PortOwnerInfo? GetTcpPortOwner(int port, IReadOnlySet<int>? excludePids = null)
    {
        try
        {
            int bufferSize = 0;
            _ = GetExtendedTcpTable(IntPtr.Zero, ref bufferSize, true, AfInet, TcpTableOwnerPidListener, 0);
            if (bufferSize <= 0)
            {
                return FallbackPortCheck(port);
            }

            IntPtr tcpTablePtr = Marshal.AllocHGlobal(bufferSize);
            try
            {
                uint ret = GetExtendedTcpTable(tcpTablePtr, ref bufferSize, true, AfInet, TcpTableOwnerPidListener, 0);
                if (ret != 0)
                {
                    return FallbackPortCheck(port);
                }

                int rowCount = Marshal.ReadInt32(tcpTablePtr);
                IntPtr rowPtr = tcpTablePtr + sizeof(int);
                int rowSize = Marshal.SizeOf<MIB_TCPROW_OWNER_PID>();

                for (int i = 0; i < rowCount; i++)
                {
                    var row = Marshal.PtrToStructure<MIB_TCPROW_OWNER_PID>(rowPtr);
                    int localPort = ((int)(row.dwLocalPort & 0xFF) << 8) | ((int)(row.dwLocalPort >> 8) & 0xFF);
                    int pid = (int)row.dwOwningPid;

                    if (localPort == port && pid > 0 && (excludePids is null || !excludePids.Contains(pid)))
                    {
                        string procName = TryGetProcessName(pid) ?? "unknown";
                        return new PortOwnerInfo(pid, procName);
                    }

                    rowPtr += rowSize;
                }
            }
            finally
            {
                Marshal.FreeHGlobal(tcpTablePtr);
            }

            return FallbackPortCheck(port);
        }
        catch
        {
            return FallbackPortCheck(port);
        }
    }

    private static PortOwnerInfo? FallbackPortCheck(int port)
    {
        try
        {
            bool listening = IPGlobalProperties.GetIPGlobalProperties()
                .GetActiveTcpListeners()
                .Any(ep => ep.Port == port);
            return listening ? new PortOwnerInfo(0, "本地进程") : null;
        }
        catch
        {
            return null;
        }
    }

    private static VerifiedProcessInfo? InspectProcess(Process proc)
    {
        string procName = proc.ProcessName;
        DateTime? startUtc = null;
        try
        {
            startUtc = proc.StartTime.ToUniversalTime();
        }
        catch
        {
            // Ignore StartTime access errors.
        }

        var (cmdLine, parentPid) = ReadCommandLineAndParentPid(proc.Id);
        int? monitorPort = ExtractMonitorPort(cmdLine);

        return new VerifiedProcessInfo(
            Pid: proc.Id,
            ProcessName: procName,
            CommandLine: cmdLine,
            ParentPid: parentPid,
            StartTimeUtc: startUtc,
            MonitorPort: monitorPort);
    }

    private static int? ExtractMonitorPort(string cmdLine)
    {
        if (string.IsNullOrWhiteSpace(cmdLine))
        {
            return null;
        }

        var match = MonitorPortRegex().Match(cmdLine);
        if (match.Success && int.TryParse(match.Groups[1].Value, out int port) && DeployManifest.IsValidPort(port))
        {
            return port;
        }
        return null;
    }

    private static (string CommandLine, int? ParentPid) ReadCommandLineAndParentPid(int pid)
    {
        if (!Environment.Is64BitProcess)
        {
            return (string.Empty, null);
        }

        IntPtr handle = OpenProcess(ProcessQueryLimitedInformation | ProcessVmRead, false, pid);
        if (handle == IntPtr.Zero)
        {
            return (string.Empty, null);
        }

        try
        {
            var pbi = new PROCESS_BASIC_INFORMATION();
            int status = NtQueryInformationProcess(
                handle,
                ProcessBasicInformationClass,
                ref pbi,
                Marshal.SizeOf<PROCESS_BASIC_INFORMATION>(),
                out _);

            if (status != 0 || pbi.PebBaseAddress == IntPtr.Zero)
            {
                return (string.Empty, null);
            }

            int? parentPid = pbi.InheritedFromUniqueProcessId != IntPtr.Zero
                ? pbi.InheritedFromUniqueProcessId.ToInt32()
                : null;

            // x64 PEB -> ProcessParameters pointer is at offset 0x20.
            byte[] ptrBuf = new byte[8];
            if (!ReadProcessMemory(handle, pbi.PebBaseAddress + 0x20, ptrBuf, ptrBuf.Length, out _))
            {
                return (string.Empty, parentPid);
            }

            long procParamsAddr = BitConverter.ToInt64(ptrBuf, 0);
            if (procParamsAddr == 0)
            {
                return (string.Empty, parentPid);
            }

            // x64 RTL_USER_PROCESS_PARAMETERS -> CommandLine UNICODE_STRING is at offset 0x70.
            int unicodeSize = Marshal.SizeOf<UNICODE_STRING_64>();
            byte[] unicodeBuf = new byte[unicodeSize];
            if (!ReadProcessMemory(handle, new IntPtr(procParamsAddr + 0x70), unicodeBuf, unicodeSize, out _))
            {
                return (string.Empty, parentPid);
            }

            ushort byteLen = BitConverter.ToUInt16(unicodeBuf, 0);
            ulong strPtr = BitConverter.ToUInt64(unicodeBuf, 8);
            if (byteLen == 0 || strPtr == 0)
            {
                return (string.Empty, parentPid);
            }

            int cappedLen = Math.Min((int)byteLen, 32768);
            byte[] cmdBuf = new byte[cappedLen];
            if (!ReadProcessMemory(handle, new IntPtr((long)strPtr), cmdBuf, cappedLen, out IntPtr bytesRead))
            {
                return (string.Empty, parentPid);
            }

            int actualBytes = Math.Min(cappedLen, bytesRead.ToInt32());
            string cmdLine = System.Text.Encoding.Unicode.GetString(cmdBuf, 0, actualBytes).TrimEnd('\0');
            return (cmdLine, parentPid);
        }
        catch
        {
            return (string.Empty, null);
        }
        finally
        {
            CloseHandle(handle);
        }
    }
}
