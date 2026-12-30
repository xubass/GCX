@echo off
setlocal
if "%~1"=="" (
  start "" pythonw.exe "%~dp0console.pyw"
) else (
  start "" pythonw.exe "%~dp0console.pyw" "%~1"
)
