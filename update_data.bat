@echo off
rem Double-click after the game client updates: re-exports every book from the
rem client, shows what changed, runs the tests, then asks before publishing.
rem Keep this file ASCII-only: cmd.exe reads .bat with the ANSI codepage,
rem so non-ASCII text gets mangled. The messages live in scripts\update_data.py.
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
rem The exports need UnityPy and lz4. A brand-new Python often has no wheels for
rem them yet (3.15 on Windows did not), so a second environment on an older
rem Python, .venv313, is used when it exists; otherwise .venv.
set "PY=.venv313\Scripts\python.exe"
if not exist "%PY%" set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo No Python environment found. Make one that can install UnityPy and lz4:
  echo   winget install Python.Python.3.13 --scope user
  echo   py -3.13 -m venv .venv313
  echo   .venv313\Scripts\python -m pip install -r requirements.txt UnityPy Pillow
  echo or, with a Python that has wheels for them:
  echo   python -m venv .venv
  echo   .venv\Scripts\python -m pip install -r requirements.txt UnityPy
  pause
  exit /b 1
)
rem Smart App Control / App Control can block the unsigned python.exe launcher
rem that uv writes into a venv. When that happens, run the venv's base
rem interpreter (the "home" in pyvenv.cfg) with the venv's packages on PYTHONPATH.
"%PY%" -c "pass" >nul 2>nul
if errorlevel 1 call :use_base
"%PY%" -c "import UnityPy, lz4" 2>nul
if errorlevel 1 (
  echo %PY% cannot import UnityPy and lz4, so the exports would fail.
  echo Install them into that environment, or create .venv313 as described in the README.
  pause
  exit /b 1
)
"%PY%" scripts\update_data.py
set "CODE=%ERRORLEVEL%"
echo.
pause
endlocal & exit /b %CODE%

:use_base
for %%V in ("%PY%\..\..") do set "VENV=%%~fV"
if not exist "%VENV%\pyvenv.cfg" exit /b 0
set "BASE="
for /f "tokens=1,* delims==" %%a in ('findstr /b /c:"home" "%VENV%\pyvenv.cfg"') do set "BASE=%%b"
if not defined BASE exit /b 0
for /f "tokens=* delims= " %%h in ("%BASE%") do set "BASE=%%h"
if not exist "%BASE%\python.exe" exit /b 0
echo %PY% could not start (blocked by Windows?); using %BASE%\python.exe instead.
set "PYTHONPATH=%VENV%\Lib\site-packages"
set "PY=%BASE%\python.exe"
exit /b 0
