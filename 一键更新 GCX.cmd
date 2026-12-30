@echo off
setlocal
pushd "%~dp0" || exit /b 1
python.exe -I -B -X utf8 release\publish.py --install
set "code=%errorlevel%"
popd
if not "%code%"=="0" pause
exit /b %code%
