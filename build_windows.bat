@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 (
    echo [!] Could not open the folder this script is in.
    pause
    exit /b 1
)

set "APP_NAME=iPhone Spoofer"
set /p VERSION=<VERSION

echo ==================================================
echo   Building %APP_NAME% v%VERSION% for Windows
echo ==================================================
echo.

:: ── Find Python 3.10 to 3.14 ─────────────────────────
:: Running each one skips the Microsoft Store's stand-in, which only opens the Store. Wi-Fi needs 3.13 or newer.
:: From 3.15 on a library needs python3t.dll. PyInstaller leaves that out, and the app could never connect.
set "PYTHON="
for %%p in ("py -3.13" "py -3.14" "py" "python" "python3") do (
    if not defined PYTHON (
        %%~p -c "import sys; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 14))" >nul 2>&1 && set "PYTHON=%%~p"
    )
)
if not defined PYTHON (
    echo [!] No Python from 3.10 to 3.14 was found. Install 3.13 from python.org
    pause
    exit /b 1
)

%PYTHON% -c "import sys; print('    Using Python', sys.version.split()[0], 'at', sys.executable)"

:: ── Venv and dependencies ────────────────────────────
set "VPYTHON=.venv\Scripts\python.exe"
:: start.bat may have made it with a newer one.
if exist "%VPYTHON%" "%VPYTHON%" -c "import sys; sys.exit(sys.version_info[:2] > (3, 14))" >nul 2>&1 || rmdir /s /q .venv 2>nul
if not exist "%VPYTHON%" (
    echo [1/4] Creating virtual environment...
    %PYTHON% -m venv .venv
    if errorlevel 1 (
        echo [!] Could not create the .venv folder. The reason is above.
        pause
        exit /b 1
    )
)
echo [2/4] Installing dependencies...
"%VPYTHON%" -m pip install --disable-pip-version-check --no-cache-dir -q -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [!] Could not install what the build needs. The reason is above.
    pause
    exit /b 1
)

:: ── Clean ────────────────────────────────────────────
echo [3/4] Cleaning previous build...
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul
del /q *.spec 2>nul

:: ── Build ────────────────────────────────────────────
echo [4/4] Building executable...
echo       This takes 3-5 minutes...

"%VPYTHON%" -m PyInstaller ^
    --name "%APP_NAME%" ^
    --windowed ^
    --onedir ^
    --noconfirm ^
    --clean ^
    --log-level WARN ^
    --add-data "templates;templates" ^
    --add-data "static;static" ^
    --collect-all pymobiledevice3 ^
    --recursive-copy-metadata pymobiledevice3 ^
    --collect-all pytun_pmd3 ^
    --collect-all webview ^
    --hidden-import pymobiledevice3.cli.remote ^
    --hidden-import pymobiledevice3.remote.tunnel_service ^
    --hidden-import webview.platforms.edgechromium ^
    --hidden-import webview.platforms.mshtml ^
    main_app.py
if errorlevel 1 (
    echo [!] The build failed. The reason is above.
    pause
    exit /b 1
)
if not exist "dist\%APP_NAME%\%APP_NAME%.exe" (
    echo [!] The build made no app.
    pause
    exit /b 1
)

:: The tunnel makes a network adapter with this file, and nothing tells PyInstaller about it.
dir /s /b "dist\%APP_NAME%\wintun.dll" >nul 2>&1
if errorlevel 1 (
    echo [!] The built app has no wintun.dll, so it could never connect to an iPhone.
    pause
    exit /b 1
)

echo.
echo ==================================================
echo   Build complete!
echo ==================================================
echo.
echo   Output: dist\%APP_NAME%\
echo   Run:    dist\%APP_NAME%\%APP_NAME%.exe
echo.
pause
