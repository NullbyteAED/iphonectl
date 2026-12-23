@echo off
setlocal
set "PSModulePath="
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0iphonectl-main.ps1" %*
exit /b %ERRORLEVEL%
