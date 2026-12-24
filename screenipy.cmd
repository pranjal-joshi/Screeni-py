@echo off
rem Screeni-py launcher for Windows. Sets up Python 3.13 and dependencies with uv on first use.
rem Usage: screenipy.cmd [--universe "Nifty 200"]   or   screenipy.cmd cli   or   screenipy.cmd gui
setlocal
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
    echo uv is required. Install it with: winget install astral-sh.uv
    exit /b 1
)
uv sync --frozen --quiet --no-install-project --no-dev
if errorlevel 1 if not exist .venv\Scripts\python.exe exit /b 1
set "PY=%~dp0.venv\Scripts\python.exe"
set "PYTHONPATH=%~dp0src"
set PYTHONUTF8=1
if /i "%~1"=="cli" goto cli
if /i "%~1"=="gui" goto gui
"%PY%" -m tui.app %*
exit /b %errorlevel%
:cli
cd src
set SCREENIPY_GUI=
"%PY%" screenipy.py
exit /b %errorlevel%
:gui
cd src
set SCREENIPY_GUI=TRUE
"%PY%" -m streamlit run streamlit_app.py --server.port=8501 --server.address=127.0.0.1
exit /b %errorlevel%
