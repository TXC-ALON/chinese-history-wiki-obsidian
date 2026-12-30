@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py >nul 2>&1
if errorlevel 1 (
    python -X utf8 setup_sources.py %*
) else (
    py -3 -X utf8 setup_sources.py %*
)
set "rc=%errorlevel%"
if not "%rc%"=="0" echo Setup failed. See SOURCE_DATABASE.md and the error above.
popd
pause
exit /b %rc%
