@echo off
setlocal
set "PSModulePath="
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1" %*
if errorlevel 1 (pause & exit /b 1)
pause
(goto) 2>nul & cd /d "%TEMP%" & del "%~f0" & rmdir "%~dp0." 2>nul
