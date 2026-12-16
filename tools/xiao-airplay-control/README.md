# XIAO AirPlay Control Panel (`XiaoAirPlayControl`)

Windows desktop control panel and detached supervisor scripts for XIAO Headless AirPlay (`vision.headless_airplay`) and its local monitor server.

## Features

- **Date-stamped versioning**: `FileVersion` (`1.2.<yyyy>.<MMdd>`) and `InformationalVersion` (`v1.2.0-<yyyyMMdd>.<gitSha>`) embedded at build time and recorded in `VERSION.txt` / `deploy.json`.
- **Verified process liveness**: Checks process name, command line (`xiao_airplay_launcher.py` / `vision.headless_airplay` / `uxplay.exe`), process start timestamp (`pid_start_utc`), and XIAO-specific `/api/health` schema—preventing Windows PID-reuse false positives.
- **Start / Restart / Stop**: Supports safe one-click restart (`-Action Restart`) and unconditional stale PID cleanup on stop.
- **Configurable port & auto-discovery**: Defaults to port `8768` with auto-discovery across `8768..8799`, persisted in `<runtime_dir>/config.json` without overwriting existing fields such as `monitor_token`.

## Publishing from `main`

`publish.ps1` enforces publishing from a clean `main` branch and writes machine-local paths to an untracked `deploy.json` in the target runtime directory:

```powershell
.\tools\xiao-airplay-control\publish.ps1 `
  -PublishDir "<path-to-runtime-app>" `
  -RuntimeDir "<path-to-runtime-state>" `
  -CleanLegacySource
```
