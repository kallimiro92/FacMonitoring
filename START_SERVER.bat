@echo off
title FacMonitoring v1.0 - Server Modus
cd /d "%~dp0"
echo.
echo ============================================================
echo   FacMonitoring v1.0 - Server Modus
echo   Startet neu und oeffnet automatisch den Browser...
echo   Beenden mit STRG+C
echo ============================================================
echo.
python -c "import urllib.request; urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8080/api/shutdown', method='POST'), timeout=1)" 2>nul
timeout /t 1 /nobreak >nul
python watcher.py --server --open
if errorlevel 1 (
    echo.
    echo [HINWEIS] Python 3 wurde nicht gefunden.
    echo Bitte Python 3 installieren: https://www.python.org/downloads/
    pause
)
exit
