@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONPATH="
set "PYTHONHOME="
if exist ".venv\Scripts\python.exe" goto deps
py -3.12 -m venv .venv 2>nul
if not errorlevel 1 goto deps
python -c "import sys; assert sys.version_info[:2] == (3, 12)" >nul 2>&1
if errorlevel 1 goto needpython
python -m venv .venv
if errorlevel 1 goto fail
:deps
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import sys; assert sys.version_info[:2] == (3, 12)" >nul 2>&1
if errorlevel 1 goto needpython
if /i "%~1"=="install" goto install
"%PY%" -c "import win32crypt, win32com.client, tzdata; from importlib.metadata import version; assert version('lark-oapi') == '1.9.0'" >nul 2>&1
if not errorlevel 1 goto launch
:install
"%PY%" -m pip install --disable-pip-version-check -r windows_requirements.txt
if errorlevel 1 goto fail
if /i "%~1"=="install" exit /b 0
:launch
"%PY%" windows_setup.py
if errorlevel 1 goto fail
exit /b 0
:needpython
echo Please install Python 3.12 for Windows with the Python launcher.
echo https://www.python.org/downloads/windows/
echo Or run: winget install -e --id Python.Python.3.12
goto fail
:fail
echo Setup or startup failed. See WINDOWS.md
if /i not "%~1"=="install" pause
exit /b 1
