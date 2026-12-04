@echo off
rem Cartly Support: starts the gateway and the app, then opens the browser.
rem Double-click this file. Close the two minimized windows to stop everything.
setlocal
cd /d "%~dp0"

set GATEWAY_URL=http://127.0.0.1:8000/health
set APP_URL=http://127.0.0.1:8001

where uv >nul 2>nul
if errorlevel 1 (
  echo Cartly Support needs "uv". Install it from https://docs.astral.sh/uv/ and try again.
  pause
  exit /b 1
)

echo Starting Cartly Support...

rem The gateway may already be running (for example from another window).
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing '%GATEWAY_URL%' -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  start "Cartly - AI gateway" /min cmd /k uv run uvicorn gateway.app:app --host 127.0.0.1 --port 8000
) else (
  echo The AI gateway is already running.
)

powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing '%APP_URL%/health' -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  start "Cartly - Support app" /min cmd /k uv run uvicorn app.main:app --host 127.0.0.1 --port 8001
)

rem Wait (up to 60 s) until the app answers, then open it.
powershell -NoProfile -Command "for ($i = 0; $i -lt 120; $i++) { try { Invoke-WebRequest -UseBasicParsing '%APP_URL%/health' -TimeoutSec 1 | Out-Null; exit 0 } catch { Start-Sleep -Milliseconds 500 } }; exit 1"
if errorlevel 1 (
  echo Cartly Support didn't start. Check the "Cartly - Support app" window for details.
  pause
  exit /b 1
)

start "" "%APP_URL%/"
echo Cartly Support is open in your browser.
timeout /t 3 >nul
endlocal
