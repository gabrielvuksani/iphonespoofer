@echo off
setlocal

echo ==================================================
echo   iPhone Location Spoofer (Windows Dev Mode)
echo ==================================================
echo.

:: ── Find Python 3.10 or newer ────────────────────────
:: Running each one skips the Microsoft Store's stand-in, which only opens the Store.
set "PYTHON="
for %%p in (py python python3) do (
    if not defined PYTHON (
        %%p -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && set "PYTHON=%%p"
    )
)
if not defined PYTHON (
    echo [!] Python 3.10 or newer was not found.
    echo     Install it from https://www.python.org/downloads/
    echo     and tick "Add Python to PATH".
    pause
    exit /b 1
)

:: ── Venv and dependencies ────────────────────────────
set "VPYTHON=.venv\Scripts\python.exe"
if not exist "%VPYTHON%" (
    echo [*] Creating virtual environment...
    %PYTHON% -m venv .venv
)
echo [*] Installing dependencies...
"%VPYTHON%" -m pip install --disable-pip-version-check --no-cache-dir -q -r requirements.txt
if errorlevel 1 (
    echo [!] Could not install what the app needs. The reason is above.
    pause
    exit /b 1
)

:: ── iTunes check ─────────────────────────────────────
where /q iTunes 2>nul
if errorlevel 1 (
    echo.
    echo [!] iTunes not found. iTunes is required on Windows for USB device communication.
    echo     Download from: https://www.apple.com/itunes/
    echo.
)

:: ── Check port ───────────────────────────────────────
netstat -ano | findstr /c:":8080 " | findstr LISTENING >nul
if not errorlevel 1 (
    echo [!] Port 8080 is already in use. Close the other app and try again.
    pause
    exit /b 1
)

:: ── Launch ───────────────────────────────────────────
:: The app starts the tunnel itself, and stops it again when you quit.
echo.
echo [*] Starting. When Windows asks for admin rights, click Yes. The iPhone connection needs them.
echo.
start /b cmd /c "timeout /t 2 >nul && start http://localhost:8080"
"%VPYTHON%" app.py
pause
