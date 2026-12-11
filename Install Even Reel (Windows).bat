@echo off
REM Even Reel for Windows - double-click to install.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
echo.
pause
