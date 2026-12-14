@echo off
rem 从“中完整性”的安装位置启动桌面壳：托盘图标才能正常显示
set EXE=%LOCALAPPDATA%\LoomConsole\Loom Console.exe
if exist "%EXE%" (
  start "" "%EXE%"
) else (
  start "" "%~dp0desktop\Loom Console.exe"
)
