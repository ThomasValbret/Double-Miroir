@echo off
setlocal
cd /d "%~dp0..\.."
py -3.12 scripts\installer\manager.py %*
if errorlevel 1 pause
