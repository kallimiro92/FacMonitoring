@echo off
title FacMonitoring v1.0 - Server Modus
cd /d "%~dp0"
echo.
echo ============================================================
echo   FacMonitoring v1.0 - Dedicated Server Modus
echo   Erreichbar ueber: http://SERVER-IP:8080
echo   Beenden mit STRG+C
echo ============================================================
echo.
python watcher.py --server --open
if errorlevel 1 (
    echo.
    echo [HINWEIS] Python 3 wurde nicht gefunden.
    echo Bitte Python 3 installieren: https://www.python.org/downloads/
    pause
)
