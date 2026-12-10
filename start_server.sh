#!/usr/bin/env bash
cd "$(dirname "$0")"
echo "============================================================"
echo "  FacMonitoring v1.0 - Dedicated Server Modus"
echo "  Erreichbar ueber: http://SERVER-IP:8080"
echo "  Beenden mit STRG+C"
echo "============================================================"
python3 watcher.py --server
