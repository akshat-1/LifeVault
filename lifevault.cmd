@echo off
rem LifeVault launcher for Windows.
rem   lifevault setup            create backend\.venv, install, build the web UI
rem   lifevault start [--open]   run in the background, print the URL
rem   lifevault stop [--force]   save, sync and stop
rem   lifevault restart ^| status ^| open ^| run
rem Python: %LIFEVAULT_PYTHON%, else backend\.venv, else the "py -3" launcher.
setlocal EnableExtensions
set "ROOT=%~dp0"
set "BACKEND=%ROOT%backend"
set "FRONTEND=%ROOT%frontend"
set "CMD=%~1"
if "%CMD%"=="" set "CMD=start"
if not "%~1"=="" shift

rem PY_EXE is always quoted when used (paths may contain spaces); PY_ARGS stays separate.
set "PY_EXE="
set "PY_ARGS="
if defined LIFEVAULT_PYTHON set "PY_EXE=%LIFEVAULT_PYTHON%"
if not defined PY_EXE if exist "%BACKEND%\.venv\Scripts\python.exe" set "PY_EXE=%BACKEND%\.venv\Scripts\python.exe"
if not defined PY_EXE (
  where py >nul 2>nul && (set "PY_EXE=py" & set "PY_ARGS=-3") || (set "PY_EXE=python")
)

set "ARGS="
:collect
if "%~1"=="" goto run
set "ARGS=%ARGS% %1"
shift
goto collect

:run
if /I "%CMD%"=="setup" goto setup
if not exist "%FRONTEND%\dist\index.html" (
  if /I "%CMD%"=="start" call :build_ui
  if /I "%CMD%"=="run" call :build_ui
)
pushd "%BACKEND%"
"%PY_EXE%" %PY_ARGS% -m app %CMD% %ARGS%
set "CODE=%ERRORLEVEL%"
popd
exit /b %CODE%

:setup
if not exist "%BACKEND%\.venv\Scripts\python.exe" (
  echo Creating backend\.venv...
  "%PY_EXE%" %PY_ARGS% -m venv "%BACKEND%\.venv" || exit /b 1
)
"%BACKEND%\.venv\Scripts\python.exe" -m pip install --upgrade pip >nul
"%BACKEND%\.venv\Scripts\python.exe" -m pip install -e "%BACKEND%" || exit /b 1
call :build_ui
echo Done. Start LifeVault with: lifevault start --open
exit /b 0

:build_ui
rem Release bundles ship the web UI prebuilt and have no sources to build.
if not exist "%FRONTEND%\package.json" exit /b 0
where npm >nul 2>nul || (echo Node.js not found: skipping the web UI build. & exit /b 0)
echo Building the web UI...
pushd "%FRONTEND%"
call npm ci --no-audit --no-fund && call npm run build
popd
exit /b 0
