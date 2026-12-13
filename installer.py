#!/usr/bin/env python3
"""
FacMonitoring v1.0 - Grafischer Setup-Assistent (Windows)
- Startet sauber über signiertes Python (pythonw.exe) -> KEINE Blockade durch Windows Smart App Control!
- Freie Wahl des Installationsordners (überschreibt alte Versionen sauber & entfernt alte .exe-Reste)
- Erkennt beim Start sofort automatisch den neuesten Spielstand nach Änderungsdatum
- Registriert sich unter Windows -> Einstellungen -> Installierte Apps (ohne Admin-Rechte)
- Direkter "Deinstallieren"-Button im Setup
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

SOURCE_DIR = Path(__file__).resolve().parent
UNINSTALL_REG_KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\FacMonitoring"


def detect_standard_savegame_info() -> tuple[str, int]:
    """Prüft den Windows-Standardpfad für Standard-Savegames (Steam & Epic Games)."""
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\FactoryGame\Saved\SaveGames"),
        os.path.expandvars(r"%USERPROFILE%\AppData\Local\FactoryGame\Saved\SaveGames"),
    ]
    for raw_p in candidates:
        if raw_p and os.path.isdir(raw_p):
            try:
                cnt = sum(1 for _ in Path(raw_p).rglob("*.sav"))
            except Exception:
                cnt = 0
            return raw_p, cnt
    return "", 0


def default_install_dir() -> str:
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        return str(Path(local_app) / "Programs" / "FacMonitoring")
    return str(Path.home() / "FacMonitoring")


def stop_running_leitstand():
    """Beendet eventuell noch laufende alte Instanzen vor Update/Deinstallation."""
    if os.name != "nt":
        return
    # 1. Sauber über lokalen Shutdown-Endpunkt (beendet auch pythonw-Instanz)
    try:
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:8080/api/shutdown", method="POST")
        urllib.request.urlopen(req, timeout=1.0)
        time.sleep(0.4)
    except Exception:
        pass
    # 2. Falls noch eine alte .exe läuft
    subprocess.run(
        ["taskkill", "/IM", "FacMonitoring.exe", "/F"],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    time.sleep(0.3)


def register_windows_uninstaller(target_dir: Path, icon_path: str):
    if os.name != "nt":
        return False, "Kein Windows"
    uninst_bat = target_dir / "Deinstallieren.bat"
    entries = [
        ("DisplayName", "REG_SZ", "FacMonitoring"),
        ("DisplayVersion", "REG_SZ", "1.0"),
        ("Publisher", "REG_SZ", "FacMonitoring"),
        ("InstallLocation", "REG_SZ", str(target_dir)),
        ("DisplayIcon", "REG_SZ", icon_path),
        ("UninstallString", "REG_SZ", f'cmd.exe /c "{uninst_bat}"'),
        ("NoModify", "REG_DWORD", "1"),
        ("NoRepair", "REG_DWORD", "1"),
    ]
    for name, reg_type, val in entries:
        res = subprocess.run(
            ["reg", "add", UNINSTALL_REG_KEY, "/v", name, "/t", reg_type, "/d", val, "/f"],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            return False, (res.stderr or res.stdout or "Registry-Fehler").strip()
    return True, "OK"


def unregister_windows_uninstaller():
    if os.name != "nt":
        return
    subprocess.run(
        ["reg", "delete", UNINSTALL_REG_KEY, "/f"],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def create_windows_shortcut(lnk_path: Path, target_path: str, work_dir: str, icon_location: str, description: str, arguments: str = "") -> tuple[bool, str]:
    env = os.environ.copy()
    env["FM_LNK"] = str(lnk_path)
    env["FM_TARGET"] = str(target_path)
    env["FM_WORKDIR"] = str(work_dir)
    env["FM_ICON"] = str(icon_location)
    env["FM_DESC"] = str(description)
    env["FM_ARGS"] = str(arguments)

    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$s = $ws.CreateShortcut($env:FM_LNK); "
        "$s.TargetPath = $env:FM_TARGET; "
        "$s.WorkingDirectory = $env:FM_WORKDIR; "
        "if ($env:FM_ARGS) { $s.Arguments = $env:FM_ARGS }; "
        "if ($env:FM_ICON) { $s.IconLocation = $env:FM_ICON }; "
        "$s.Description = $env:FM_DESC; "
        "$s.Save()"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        env=env,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode == 0 and lnk_path.exists():
        return True, str(lnk_path)
    err = (res.stderr or res.stdout or "Unbekannter Fehler").strip()
    return False, err


def get_windows_desktop_dir() -> Path:
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        p = res.stdout.strip()
        if p and os.path.isdir(p):
            return Path(p)
    except Exception:
        pass
    return Path.home() / "Desktop"


class FacMonitoringInstallerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("FacMonitoring v1.0 Setup & Deinstallation")
        self.root.geometry("670x510")
        self.root.minsize(620, 470)
        self.root.configure(bg="#0b0e14")

        ico = SOURCE_DIR / "facmonitoring.ico"
        if ico.exists():
            try:
                self.root.iconbitmap(str(ico))
            except Exception:
                pass

        self.install_path_var = tk.StringVar(value=default_install_dir())
        self.desktop_shortcut_var = tk.BooleanVar(value=True)
        self.autostart_var = tk.BooleanVar(value=False)
        self.final_install_dir: Path | None = None

        self._build_ui()

    def _build_ui(self):
        header = tk.Frame(self.root, bg="#131822", bd=0, highlightthickness=1, highlightbackground="#2a364f")
        header.pack(fill="x", padx=14, pady=(14, 10))
        accent = tk.Frame(header, bg="#ff7b00", width=5)
        accent.pack(side="left", fill="y")
        htext = tk.Frame(header, bg="#131822")
        htext.pack(side="left", fill="x", padx=12, pady=10)
        tk.Label(htext, text="FacMonitoring SETUP (v1.0)", bg="#131822", fg="#ff7b00", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        tk.Label(htext, text="Schnell-Installation ohne Smart-App-Control-Blockade (startet direkt über Python).", bg="#131822", fg="#8b9bb4", font=("Segoe UI", 9)).pack(anchor="w")

        dir_frame = tk.LabelFrame(self.root, text=" 1. Installationsordner ", bg="#131822", fg="#00f0ff", font=("Segoe UI", 9, "bold"), bd=1, relief="groove")
        dir_frame.pack(fill="x", padx=14, pady=(0, 10))

        row = tk.Frame(dir_frame, bg="#131822")
        row.pack(fill="x", padx=10, pady=10)
        self.path_entry = tk.Entry(row, textvariable=self.install_path_var, bg="#1a2130", fg="#e2e8f0", insertbackground="#00f0ff", relief="flat", font=("Consolas", 9))
        self.path_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        self.browse_btn = tk.Button(row, text="📁 Ordner wählen...", command=self.browse_folder, bg="#1a2130", fg="#00f0ff", activebackground="#243047", activeforeground="#00f0ff", relief="flat", padx=12, pady=5, cursor="hand2", font=("Segoe UI", 9, "bold"))
        self.browse_btn.pack(side="right")

        opt_frame = tk.LabelFrame(self.root, text=" 2. Installations-Optionen ", bg="#131822", fg="#00f0ff", font=("Segoe UI", 9, "bold"), bd=1, relief="groove")
        opt_frame.pack(fill="x", padx=14, pady=(0, 10))

        cb_style = dict(bg="#131822", fg="#e2e8f0", selectcolor="#1a2130", activebackground="#131822", activeforeground="#e2e8f0", font=("Segoe UI", 9))
        tk.Checkbutton(opt_frame, text='Desktop-Verknüpfung "FacMonitoring" mit Icon erstellen (1-Klick-Start)', variable=self.desktop_shortcut_var, **cb_style).pack(anchor="w", padx=10, pady=(6, 2))
        tk.Checkbutton(opt_frame, text="Mit Windows starten (Ruhemodus bis das Spiel startet, optional)", variable=self.autostart_var, **cb_style).pack(anchor="w", padx=10, pady=(2, 8))

        log_frame = tk.LabelFrame(self.root, text=" 3. Fortschritt ", bg="#131822", fg="#00f0ff", font=("Segoe UI", 9, "bold"), bd=1, relief="groove")
        log_frame.pack(fill="both", expand=True, padx=14, pady=(0, 10))

        self.progress = ttk.Progressbar(log_frame, mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=10, pady=(8, 6))

        self.log_box = scrolledtext.ScrolledText(log_frame, height=8, bg="#0b0e14", fg="#cbd5e1", font=("Consolas", 9), relief="flat", state="disabled")
        self.log_box.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        btn_row = tk.Frame(self.root, bg="#0b0e14")
        btn_row.pack(fill="x", padx=14, pady=(0, 14))

        self.install_btn = tk.Button(btn_row, text="⚙ Installieren / Überschreiben", command=self.start_install, bg="#ff7b00", fg="#0b0e14", activebackground="#ff942e", font=("Segoe UI", 9, "bold"), relief="flat", padx=14, pady=7, cursor="hand2")
        self.install_btn.pack(side="left")

        self.uninstall_btn = tk.Button(btn_row, text="🗑 Deinstallieren", command=self.start_uninstall, bg="#2b141c", fg="#ff3355", activebackground="#451926", activeforeground="#ff3355", font=("Segoe UI", 9, "bold"), relief="flat", padx=12, pady=7, cursor="hand2")
        self.uninstall_btn.pack(side="left", padx=(8, 0))

        self.launch_btn = tk.Button(btn_row, text="🚀 Starten", command=self.launch_app, bg="#00ff88", fg="#0b0e14", font=("Segoe UI", 9, "bold"), relief="flat", padx=12, pady=7, cursor="hand2", state="disabled")
        self.launch_btn.pack(side="left", padx=(8, 0))

        self.open_dir_btn = tk.Button(btn_row, text="📂 Ordner", command=self.open_install_dir, bg="#1a2130", fg="#e2e8f0", font=("Segoe UI", 9), relief="flat", padx=10, pady=7, cursor="hand2", state="disabled")
        self.open_dir_btn.pack(side="left", padx=(6, 0))

        tk.Button(btn_row, text="Schließen", command=self.root.destroy, bg="#1a2130", fg="#8b9bb4", font=("Segoe UI", 9), relief="flat", padx=10, pady=7, cursor="hand2").pack(side="right")

        self.log("Bereit. Klicke auf 'Installieren / Überschreiben'.")
        sav_dir, sav_cnt = detect_standard_savegame_info()
        if sav_dir:
            self.log(f"[OK] Savegame-Ordner automatisch erkannt: {sav_dir} ({sav_cnt} Savegame(s) gefunden)")
        else:
            self.log("[INFO] Standard-Savegame-Ordner noch nicht gefunden, kann später im FacMonitoring unter 'Einstellungen' gewählt werden.")
        self.log("Beim Start lädt der FacMonitoring automatisch immer deinen neuesten Spielstand nach Änderungsdatum.")

    def log(self, msg: str):
        def _append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.root.after(0, _append)

    def set_progress(self, value: int):
        self.root.after(0, lambda: self.progress.configure(value=value))

    def browse_folder(self):
        chosen = filedialog.askdirectory(title="Installationsordner für FacMonitoring wählen", initialdir=self.install_path_var.get() or str(Path.home()))
        if chosen:
            p = Path(chosen)
            has_existing = (p / "watcher.py").exists() or (p / "FacMonitoring.exe").exists()
            if not has_existing and p.name.lower() != "facmonitoring" and any(p.iterdir()):
                p = p / "FacMonitoring"
            self.install_path_var.set(str(p))

    def start_uninstall(self):
        raw_path = self.install_path_var.get().strip()
        target_dir = Path(raw_path) if raw_path else Path(default_install_dir())
        ok = messagebox.askyesno(
            "FacMonitoring deinstallieren",
            f"Soll der FacMonitoring jetzt komplett deinstalliert werden?\n\n"
            f"- Beendet den laufenden FacMonitoring\n"
            f"- Entfernt Desktop-Symbol, Autostart & Windows-Apps-Eintrag\n"
            f"- Löscht den Installationsordner:\n  {target_dir}",
        )
        if not ok:
            return
        self.install_btn.configure(state="disabled")
        self.uninstall_btn.configure(state="disabled")
        threading.Thread(target=self._run_uninstall, args=(target_dir,), daemon=True).start()

    def _run_uninstall(self, target_dir: Path):
        try:
            self.set_progress(25)
            self.log("\n=== DEINSTALLATION GESTARTET ===")
            stop_running_leitstand()

            self.set_progress(50)
            desktop_lnk = get_windows_desktop_dir() / "FacMonitoring.lnk"
            if desktop_lnk.exists():
                desktop_lnk.unlink(missing_ok=True)
                self.log(f"[OK] Desktop-Symbol entfernt: {desktop_lnk}")

            startup_lnk = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "FacMonitoring-Autostart.lnk"
            if startup_lnk.exists():
                startup_lnk.unlink(missing_ok=True)

            self.set_progress(75)
            unregister_windows_uninstaller()

            if target_dir.exists() and target_dir.resolve() != SOURCE_DIR.resolve():
                is_ficsit_dir = (
                    target_dir.name.lower() == "facmonitoring"
                    or (target_dir / "watcher.py").exists()
                    or (target_dir / "FacMonitoring.exe").exists()
                )
                if is_ficsit_dir:
                    shutil.rmtree(target_dir, ignore_errors=True)
                    self.log(f"[OK] Installationsordner gelöscht: {target_dir}")

            self.set_progress(100)
            self.log("=== DEINSTALLATION ABGESCHLOSSEN ===")

            def _done():
                self.install_btn.configure(state="normal")
                self.uninstall_btn.configure(state="normal")
                self.launch_btn.configure(state="disabled")
                self.open_dir_btn.configure(state="disabled")
                messagebox.showinfo("Deinstalliert", "FacMonitoring wurde vollständig entfernt.")
            self.root.after(0, _done)
        except Exception as e:
            self.log(f"[FEHLER] {e}")
            self.root.after(0, lambda: self.install_btn.configure(state="normal"))
            self.root.after(0, lambda: self.uninstall_btn.configure(state="normal"))

    def start_install(self):
        raw_path = self.install_path_var.get().strip()
        if not raw_path:
            messagebox.showwarning("Ordner fehlt", "Bitte wähle zuerst einen Installationsordner aus.")
            return
        self.install_btn.configure(state="disabled")
        self.uninstall_btn.configure(state="disabled")
        self.browse_btn.configure(state="disabled")
        self.path_entry.configure(state="disabled")
        threading.Thread(target=self._run_install, args=(Path(raw_path),), daemon=True).start()

    def _run_install(self, target_dir: Path):
        try:
            self.set_progress(15)
            self.log("[1/5] Beende alte Instanz & bereite Ordner vor...")
            stop_running_leitstand()
            target_dir.mkdir(parents=True, exist_ok=True)
            self.final_install_dir = target_dir

            # Alte blockierte .exe entfernen, falls vorhanden
            old_exe = target_dir / "FacMonitoring.exe"
            if old_exe.exists():
                old_exe.unlink(missing_ok=True)
                self.log("[OK] Alte FacMonitoring.exe entfernt.")

            self.set_progress(35)
            self.log(f"[2/5] Kopiere aktuelle Programmdateien nach: {target_dir}")
            for fname in ("index.html", "watcher.py", "facmonitoring.ico", "map_bg.jpg", "world_nodes.json", "Deinstallieren.bat", "0_ZUERST_ANLEITUNG_LESEN.txt"):
                src = SOURCE_DIR / fname
                dst = target_dir / fname
                if src.exists() and src.resolve() != dst.resolve():
                    shutil.copy2(src, dst)

            # config.json schreiben oder alten Session-Filter zurücksetzen, damit sofort immer das neueste Savegame erkannt wird
            src_cfg = SOURCE_DIR / "config.json"
            dst_cfg = target_dir / "config.json"
            if dst_cfg.exists():
                try:
                    c = json.loads(dst_cfg.read_text(encoding="utf-8"))
                    c["session_name"] = ""
                    c["selected_save"] = ""
                    c["auto_detect_standard_paths"] = True
                    dst_cfg.write_text(json.dumps(c, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    if src_cfg.exists():
                        shutil.copy2(src_cfg, dst_cfg)
            elif src_cfg.exists():
                shutil.copy2(src_cfg, dst_cfg)

            (target_dir / "FacMonitoring-Autostart.vbs").write_text(
                'Set WshShell = CreateObject("WScript.Shell")\r\n'
                'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
                'scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)\r\n'
                'WshShell.CurrentDirectory = scriptDir\r\n'
                'WshShell.Run "pythonw.exe """ & scriptDir & "\\watcher.py"" --autostart", 0, False\r\n',
                encoding="utf-8",
            )

            (target_dir / "Deinstallieren.bat").write_text(
                '@echo off\r\n'
                'title FacMonitoring - Deinstallation\r\n'
                'echo [1/4] Beende laufenden FacMonitoring...\r\n'
                'powershell -NoProfile -Command "try { Invoke-WebRequest -Method Post -Uri http://127.0.0.1:8080/api/shutdown -TimeoutSec 1 | Out-Null } catch {}"\r\n'
                'echo [2/4] Entferne Desktop-Symbol und Autostart...\r\n'
                'powershell -NoProfile -Command "$d=[Environment]::GetFolderPath(\'Desktop\'); Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $d \'FacMonitoring.lnk\')"\r\n'
                'del /Q "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\FacMonitoring-Autostart.lnk" 2>nul\r\n'
                'echo [3/4] Entferne Eintrag aus Windows Installierte Apps...\r\n'
                'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\FacMonitoring" /f >nul 2>nul\r\n'
                'echo [4/4] Loesche Programmordner...\r\n'
                'set "DIR=%~dp0"\r\n'
                'echo [OK] FacMonitoring wurde deinstalliert!\r\n'
                'timeout /t 2 /nobreak >nul\r\n'
                'start "" /b cmd /c "timeout /t 1 /nobreak >nul & rmdir /s /q "%DIR%""\r\n'
                'exit /b 0\r\n',
                encoding="utf-8",
            )

            self.set_progress(65)
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            sc_target = str(pythonw if pythonw.exists() else Path(sys.executable))
            sc_args = f'"{target_dir / "watcher.py"}"'
            ico_file = target_dir / "facmonitoring.ico"
            sc_icon = str(ico_file) if ico_file.exists() else ""

            if self.desktop_shortcut_var.get():
                desktop_dir = get_windows_desktop_dir()
                lnk_file = desktop_dir / "FacMonitoring.lnk"
                self.log(f"[3/5] Erstelle Desktop-Verknüpfung: {lnk_file}")
                ok, info = create_windows_shortcut(lnk_file, sc_target, str(target_dir), sc_icon, "FacMonitoring starten", sc_args)
                self.log("[OK] Desktop-Symbol mit FM-Icon erstellt." if ok else f"[FEHLER] Desktop-Symbol: {info}")

            self.set_progress(82)
            self.log("[4/5] Registriere unter Windows -> Installierte Apps...")
            reg_ok, reg_info = register_windows_uninstaller(target_dir, sc_icon)
            self.log("[OK] In Windows 'Installierte Apps' eingetragen." if reg_ok else f"[WARNUNG] {reg_info}")

            if self.autostart_var.get():
                startup_dir = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
                startup_lnk = startup_dir / "FacMonitoring-Autostart.lnk"
                create_windows_shortcut(startup_lnk, str(target_dir / "FacMonitoring-Autostart.vbs"), str(target_dir), sc_icon, "FacMonitoring (Autostart)")
                self.log("[5/5] Autostart aktiviert.")
            else:
                self.log("[5/5] Autostart deaktiviert (startet nur per Klick).")

            self.set_progress(100)
            self.log("\n=== INSTALLATION ABGESCHLOSSEN (v1.0) ===")
            self.log("Klicke unten auf '🚀 Starten' oder auf das Desktop-Symbol 'FacMonitoring'.")

            def _enable_done():
                self.install_btn.configure(state="normal")
                self.uninstall_btn.configure(state="normal")
                self.launch_btn.configure(state="normal")
                self.open_dir_btn.configure(state="normal")
                messagebox.showinfo(
                    "Installation abgeschlossen",
                    f"FacMonitoring (v1.0) wurde erfolgreich installiert!\n\n"
                    f"Ordner: {target_dir}\n"
                    f"- Desktop-Symbol: 'FacMonitoring' (ohne Smart-App-Control-Warnung)\n"
                    f"- Lädt beim Start automatisch immer dein neuestes Savegame.",
                )
            self.root.after(0, _enable_done)

        except Exception as e:
            self.log(f"[FEHLER] {e}")
            self.root.after(0, lambda: messagebox.showerror("Installationsfehler", str(e)))
            self.root.after(0, lambda: self.install_btn.configure(state="normal"))
            self.root.after(0, lambda: self.uninstall_btn.configure(state="normal"))

    def launch_app(self):
        if not self.final_install_dir:
            return
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        py_bin = str(pythonw if pythonw.exists() else Path(sys.executable))
        subprocess.Popen([py_bin, str(self.final_install_dir / "watcher.py")], cwd=str(self.final_install_dir))

    def open_install_dir(self):
        if self.final_install_dir and self.final_install_dir.exists():
            os.startfile(str(self.final_install_dir))


if __name__ == "__main__":
    root = tk.Tk()
    app = FacMonitoringInstallerApp(root)
    root.mainloop()
