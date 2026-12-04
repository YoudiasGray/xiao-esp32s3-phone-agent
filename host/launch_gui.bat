@echo off
where python >nul 2>nul
if %errorlevel%==0 (
  python "%~dp0xiao_desktop_gui.py"
) else (
  C:\Python312\python.exe "%~dp0xiao_desktop_gui.py"
)
