# FacMonitoring v1.0

A small local live dashboard for Satisfactory 1.0 savegames (Windows, English and German).

I made this for my second monitor so I can keep an eye on power, batteries, production rates, and broken machines without installing any mods. It only reads your save files in the background and never modifies them.

## What it does

- Reads your latest autosave automatically in the background (you can also open older saves manually).
- Shows real production rates and surplus per item, including Somersloop boosts, byproducts, and generator fuel usage.
- Lists machines with missing power, missing belts or pipes, starving inputs, missing recipes, or machines waiting for material.
- Tracks total power production, consumption, max consumption, battery charge, and warns you early if oil extractors or fuel refineries lose power.
- Shows train routes, wagon cargo, drones, and truck stations.
- Includes a project planner with standard and alternate recipes.
- Runs locally in your browser using Python 3 with no extra packages needed.
- Supports English and German (switchable in the top bar) and checks GitHub for newer releases.

## Installation (Windows)

1. Install Python 3 from https://www.python.org/downloads/ (make sure to check "Add python.exe to PATH" during setup).
2. Download `FacMonitoring-v1.0.zip` from the Releases page and extract it.
3. Run `INSTALLIEREN.bat` (normal double click, not as Administrator), pick a folder, and click Install.
4. Start it using the `FacMonitoring` desktop shortcut.

To remove it later, run `Deinstallieren.bat` or uninstall it through Windows Settings under Installed Apps.

---

## Deutsch

FacMonitoring ist ein kleines lokales Live Dashboard für Satisfactory 1.0 und 1.1 Spielstände (für den Zweitmonitor, ohne Mods). Es liest die Savegames nur aus und verändert keine Spielstände.

### Funktionen

- Erkennt automatisch das neueste Autosave im Hintergrund (ältere Spielstände lassen sich jederzeit manuell öffnen).
- Zeigt reale Produktion und Überschuss pro Item, inklusive Somersloop Boost, Nebenprodukten und Kraftwerksverbrauch.
- Findet Maschinen mit fehlendem Strom, fehlenden Bändern oder Rohren, Nachschubproblemen, fehlendem Rezept oder Leerlauf.
- Zeigt Stromerzeugung, Verbrauch, Maximalverbrauch, Akkustand und warnt frühzeitig, wenn Öl oder Treibstoff ausfällt.
- Übersicht für Züge, Waggon Ladung, Drohnen und LKW Stationen sowie ein Projektplaner für Standard und Alternativrezepte.
- Läuft komplett lokal mit Python 3 im Browser ohne zusätzliche Pakete.

### Installation

1. Python 3 installieren (https://www.python.org/downloads/) und dabei den Haken bei "Add python.exe to PATH" setzen.
2. Unter Releases die Datei `FacMonitoring-v1.0.zip` herunterladen und entpacken.
3. `INSTALLIEREN.bat` per Doppelklick starten, Ordner wählen und installieren.
4. Über das Desktop Symbol `FacMonitoring` starten. Zum Entfernen einfach `Deinstallieren.bat` nutzen oder über die Windows Einstellungen deinstallieren.

---

Support / Feedback (optional): https://paypal.me/Baschtestreamt

Note: FacMonitoring is an independent free community tool and is not affiliated with Coffee Stain Studios.
