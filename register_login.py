import sys
import sqlite3
import bcrypt
import socket
from functools import partial
from PyQt5.QtCore import pyqtSignal, Qt,QThread
from PyQt5.QtWidgets import (
    QApplication, QWidget, QMainWindow, QVBoxLayout, QFormLayout, QTabWidget,
    QLineEdit, QPushButton, QMessageBox, QLabel, QTableWidget, QTableWidgetItem,
    QHBoxLayout, QStackedWidget, QDialog, QDialogButtonBox
)
from pathlib import Path
import platform, subprocess, sys ,os
import asyncio
# from puresnmp import Client, V1, PyWrapper
import warnings
import getpass
warnings.filterwarnings(
    "ignore",
    message="Experimental SNMPv1 support",
    category=UserWarning,
    module=r"puresnmp_plugins\..*"
)
# Set up paths and constants
# BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# DB_PATH = os.path.join(BASE_DIR, "printer_data.db")
# DB_PATH = "printer_data.db"
SESSION_FILE = "session.txt"
WEBHOOK_URL = "https://dev-gateway.onzitr.com/api/customer/Product/InsertPrinterStats"
# WEBHOOK_URL = "https://localhost:7138/api/customer/Product/InsertPrinterStats"

import requests
import json
from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
    ObjectType, ObjectIdentity, get_cmd,
)
import ipaddress, unicodedata



APP_NAME = "PrinterManager"


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)

def app_data_dir() -> Path:
    # C:\Users\<user>\AppData\Local\PrinterManager
    base = Path(os.getenv("LOCALAPPDATA", Path.home()))
    p = base / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p

def resource_path(rel: str) -> Path:
    # Use bundled file if running from a one-file EXE; else alongside script
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return (base / rel).resolve()

# Decide where the DB lives
if is_frozen():
    DATA_DIR = app_data_dir()
else:
    DATA_DIR = Path(__file__).parent.resolve()

DB_PATH = DATA_DIR / "printer_data.db"

def ensure_db_seeded():
    if DB_PATH.exists():
        return
    # If you ship a seed DB with the EXE, copy it; otherwise create schema
    seed = resource_path("printer_data.db")
    if seed.exists():
        DB_PATH.write_bytes(seed.read_bytes())
        return

    # Create schema if no seed file
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS printers (
                id INTEGER PRIMARY KEY,             -- or AUTOINCREMENT if you prefer
                printer_name   TEXT NOT NULL,
                ip_address     TEXT NOT NULL,
                model          TEXT NOT NULL,
                serial_number  TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_model (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL
            )
        """)
        conn.commit()

# --- Call once at startup, before you first access the DB ---
ensure_db_seeded()




# setup scheduled tasks

def install_hourly_job(job_name="PrinterSNMPHourly"):
    """
    Register an hourly background job to run snmp_runner.py.
    Triggers once immediately, and (optional) at every logon.
    """
    try:
        python_exe = sys.executable
        script_path = str((Path(__file__).with_name("snmp_runner.py")).resolve())

        system = platform.system().lower()
        if "windows" in system:
            user_home    = Path.home()
            launcher_dir = Path(os.getenv("LOCALAPPDATA", str(user_home))) / "PrinterSNMP"
            launcher_dir.mkdir(parents=True, exist_ok=True)

            launcher_bat = launcher_dir / "run_collector.bat"
            log_path     = user_home / f".{job_name}.log"

            # Write launcher with timestamp & Tee (so you can tail the log)
            # bat = (
            #     "@echo off\r\n"
            #     f'echo [%DATE% %TIME%] Starting >> "{log_path}"\r\n'
            #     'powershell -NoProfile -Command "'
            #     f'& \'{python_exe}\' \'{script_path}\' --db \'{DB_PATH}\' --webhook \'{WEBHOOK_URL}\' --community \'public\' --log \'{log_path}\' '
            #     f'| Tee-Object -FilePath \'{log_path}\' -Append"\r\n'
            # )
            bat = (
                "@echo off\r\n"
                f'echo [%DATE% %TIME%] Starting >> "{log_path}"\r\n'
                'powershell -NoProfile -Command "'
                f'& \'{python_exe}\' \'{script_path}\' --db \'{DB_PATH}\' --webhook \'{WEBHOOK_URL}\' --community \'public\' --log \'{log_path}\' '
                f'| Tee-Object -FilePath \'{log_path}\' -Append"\r\n'
                "echo [%DATE% %TIME%] Completed >> \"{log_path}\"\r\n"
                "timeout /t 30\r\n"
            )
            launcher_bat.write_text(bat, encoding="utf-8")

            # Build current user (for hourly, we’ll pass /RU; some envs require it)
            domain = os.environ.get("USERDOMAIN")
            uname  = os.environ.get("USERNAME", getpass.getuser())
            run_user = f"{domain}\\{uname}" if domain else uname

            # 1) HOURLY task: run only when user is logged on
            subprocess.run([
                "schtasks", "/Create", "/F",
                "/TN", job_name,
                # "/SC", "HOURLY", "/MO", "1",
                "/SC", "MINUTE", "/MO", "2",
                "/TR", str(launcher_bat),
                "/RU", run_user,    # run under current user
                "/IT",              # interactive => only when logged on
                "/RL", "LIMITED",
            ], check=True)

            # 2) Try to trigger once now (best-effort)
            subprocess.run(["schtasks", "/Run", "/TN", job_name], check=False)

            subprocess.run([str(launcher_bat)], check=True)

            # 3) ONLOGON task: **no /RU**, no /IT — avoids password & policy blocks
            try:
                subprocess.run([
                    "schtasks", "/Create", "/F",
                    "/TN", f"{job_name}-OnLogon",
                    "/SC", "ONLOGON",
                    "/TR", str(launcher_bat),
                    "/RL", "LIMITED",
                ], check=True)
                print(f"✔ OnLogon task created.")
            except subprocess.CalledProcessError as e:
                # Fallback: per-user autostart via HKCU\...\Run
                print("OnLogon task blocked by policy. Falling back to HKCU Run key…")
                try:
                    run_value_name = f"{job_name}-OnLogon"
                    # Add quotes around the .bat path
                    reg_cmd = [
                        "reg", "ADD",
                        r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
                        "/V", run_value_name,
                        "/T", "REG_SZ",
                        "/D", f'"{launcher_bat}"',
                        "/F"
                    ]
                    subprocess.run(reg_cmd, check=True)
                    print(f"✔ HKCU Run key added for logon: {run_value_name}")
                except subprocess.CalledProcessError as e2:
                    raise RuntimeError(f"Failed to set Run key: {e2.stdout or e2.stderr or e2}")

            print(f"✔ Scheduler installed. Log: {log_path}\n"
                  f"Tail it with PowerShell:\n"
                  f'  Get-Content "{log_path}" -Wait')

        else:
            # *nix unchanged (cron)
            log_path = Path.home() / f".{job_name}.log"
            cmd = f'"{sys.executable}" "{script_path}" --db "{DB_PATH}" --webhook "{WEBHOOK_URL}" --community "public" --log "{log_path}"'
            cron_line = f'0 * * * * {cmd} # {job_name}'
            res = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
            existing = res.stdout if res.returncode == 0 else ""
            new_lines = [ln for ln in existing.splitlines() if job_name not in ln]
            new_lines.append(cron_line)
            blob = "\n".join(new_lines) + "\n"
            p = subprocess.Popen(["crontab", "-"], stdin=subprocess.PIPE, text=True)
            p.communicate(blob)
            if p.returncode != 0:
                raise RuntimeError("Failed to write crontab")

    except Exception as e:
        print("error message:", str(e))
        raise RuntimeError(f"Failed to create scheduler: {e}")


# def install_hourly_job(job_name="PrinterSNMPHourly"):
#     """
#     Register a 5-minute background job to run snmp_runner.py.
#     Runs headless (no CMD window) and continues after reboot,
#     but only does work while session.txt exists.
#     """
#     try:
#         python_exe = sys.executable
#         script_path = str((Path(__file__).with_name("snmp_runner.py")).resolve())

#         system = platform.system().lower()
#         if "windows" in system:
#             user_home = Path.home()

#             # --- State & logs in ProgramData (readable by SYSTEM)
#             state_dir     = Path(r"C:\ProgramData\PrinterSNMP")
#             state_dir.mkdir(parents=True, exist_ok=True)
#             session_flag  = state_dir / "session.txt"                           # <-- use this
#             log_path      = state_dir / f"{job_name}.log"

#             # You can KEEP your .bat if you want (it won't show a window under SYSTEM Session 0).
#             launcher_dir  = Path(os.getenv("LOCALAPPDATA", str(user_home))) / "PrinterSNMP"
#             launcher_dir.mkdir(parents=True, exist_ok=True)
#             launcher_bat  = launcher_dir / "run_collector.bat"

#             # Write a simple launcher (no Tee; log inside Python instead)
#             bat = (
#                 "@echo off\r\n"
#                 f'echo [%DATE% %TIME%] Starting >> "{log_path}"\r\n'
#                 f'"{python_exe}" "{script_path}" '
#                 f'--db "{DB_PATH}" --webhook "{WEBHOOK_URL}" --community "public" '
#                 f'--log "{log_path}" --session-flag "{session_flag}"\r\n'
#             )
#             launcher_bat.write_text(bat, encoding="utf-8")

#             # Create/replace a SYSTEM task that runs every 5 minutes (no window, runs across reboot)
#             subprocess.run([
#                 "schtasks", "/Create", "/F",
#                 "/TN", job_name,
#                 "/SC", "MINUTE", "/MO", "5",
#                 "/TR", str(launcher_bat),
#                 "/RU", "SYSTEM",     # <-- key change: headless Session 0, survives reboot
#                 "/RL", "LIMITED",
#             ], check=True)

#             # OPTIONAL: trigger one run right now (still background; no window)
#             subprocess.run(["schtasks", "/Run", "/TN", job_name], check=False)

#             print(f"✔ Scheduler installed. Log: {log_path}\n"
#                   f"Check history in Task Scheduler (Library → {job_name} → History).")

#         else:
#             # unchanged cron branch...
#             log_path = Path.home() / f".{job_name}.log"
#             cmd = f'"{sys.executable}" "{script_path}" --db "{DB_PATH}" --webhook "{WEBHOOK_URL}" --community "public" --log "{log_path}"'
#             res = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
#             existing = res.stdout if res.returncode == 0 else ""
#             new_lines = [ln for ln in existing.splitlines() if job_name not in ln]
#             new_lines.append(f'*/5 * * * * {cmd} # {job_name}')
#             blob = "\n".join(new_lines) + "\n"
#             p = subprocess.Popen(["crontab", "-"], stdin=subprocess.PIPE, text=True)
#             p.communicate(blob)
#             if p.returncode != 0:
#                 raise RuntimeError("Failed to write crontab")

#     except Exception as e:
#         print("error message:", str(e))
#         raise RuntimeError(f"Failed to create scheduler: {e}")


def uninstall_hourly_job(job_name="PrinterSNMPHourly"):
    system = platform.system().lower()
    if "windows" in system:
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", job_name], check=False)
    else:
        res = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
        existing = res.stdout if res.returncode == 0 else ""
        new_lines = [ln for ln in existing.splitlines() if job_name not in ln]
        blob = "\n".join(new_lines) + ("\n" if new_lines else "")
        subprocess.run(["crontab", "-"], input=blob, text=True)

# === Task Scheduler setup end ===




def strict_ipv4(ip_raw: object) -> str:
    # Normalize to text
    if isinstance(ip_raw, (bytes, bytearray)):
        # try utf-8 → utf-16-le → latin-1 and strip NULs
        for enc in ("utf-8", "utf-16-le", "latin-1"):
            try:
                s = ip_raw.decode(enc)
                break
            except Exception:
                continue
        else:
            s = str(ip_raw)
    else:
        s = str(ip_raw)

    # Unicode normalize + remove NULs + trim
    s = unicodedata.normalize("NFKC", s).replace("\x00", "").strip()

    # Keep ONLY digits and dots
    s = "".join(ch for ch in s if (ch.isdigit() or ch == "."))

    # Validate IPv4 (raises if invalid)
    ipaddress.IPv4Address(s)
    return s

# -------- Printer-MIB supplies helpers --------
# Columns we’ll probe: Description & Level (Printer-MIB prtMarkerSuppliesTable)
OID_DESC_BASE  = "1.3.6.1.2.1.43.11.1.1.6.1"   # prtMarkerSuppliesDescription.1.<idx>
OID_LEVEL_BASE = "1.3.6.1.2.1.43.11.1.1.9.1"   # prtMarkerSuppliesLevel.1.<idx>

def _to_int(val, default=None):
    try:
        return int(val)
    except Exception:
        return default
    
def _toner_status(percent_or_none: int) -> str:
    """Map Printer-MIB semantics: -3 unknown, -2 not-available, -1 other, 0..100 percent."""
    if percent_or_none is None or percent_or_none < 0:
        return "Unknown"
    if percent_or_none == 0:
        return "Empty"
    if percent_or_none < 20:
        return "Low"
    if percent_or_none < 60:
        return "Medium"
    return "Full"

def _classify_color(desc: str) -> str | None:
    """Return 'black'|'cyan'|'magenta'|'yellow' (or None) based on the supply description."""
    if not desc:
        return None
    d = desc.lower()
    # common vendor strings: "black", "k", "bk", "cyan" / "magenta" / "yellow" / "y"
    if "black" in d or d == "k" or " k " in d or d.endswith(" k") or " bk" in d:
        return "black"
    if "cyan" in d or d.endswith(" c") or " c " in d:
        return "cyan"
    if "magenta" in d or d.endswith(" m") or " m " in d:
        return "magenta"
    if "yellow" in d or d.endswith(" y") or " y " in d:
        return "yellow"
    return None

def probe_supplies_colors(ip: str, community: str = "public", max_idx: int = 10, timeout: int = 3):
    """
    Probe first N rows of prtMarkerSuppliesTable and extract color toner levels if present.
    Returns:
      {
        "is_color": bool,
        "colors": { "black": {"level": int|None, "status": str, "desc": str|None}, ... },
        "raw": [ {"idx": i, "desc": str, "level": int|None} ... ]
      }
    """
    result = {
        "is_color": False,
        "colors": {
            "black":   {"level": None, "status": "Unknown", "desc": None},
            "cyan":    {"level": None, "status": "Unknown", "desc": None},
            "magenta": {"level": None, "status": "Unknown", "desc": None},
            "yellow":  {"level": None, "status": "Unknown", "desc": None},
        },
        "raw": []
    }

    for idx in range(1, max_idx + 1):
        desc_oid  = f"{OID_DESC_BASE}.{idx}"
        level_oid = f"{OID_LEVEL_BASE}.{idx}"

        desc  = fetch_snmp(ip, desc_oid, community, timeout=timeout)
        level = fetch_snmp(ip, level_oid, community, timeout=timeout)

        # Skip rows with full SNMP error & no numeric level
        if (isinstance(desc, str) and desc.startswith("__SNMP_ERROR__")) and not _to_int(level, None):
            continue

        level_int = _to_int(level, None)
        result["raw"].append({"idx": idx, "desc": (None if isinstance(desc, str) and desc.startswith("__SNMP_ERROR__") else str(desc)), "level": level_int})

        color = _classify_color(str(desc) if desc else "")
        if color:
            result["colors"][color]["level"]  = level_int
            result["colors"][color]["status"] = _toner_status(level_int)
            result["colors"][color]["desc"]   = None if desc is None else str(desc)

    # Heuristic: if any of C/M/Y present, it's a color printer
    if any(result["colors"][c]["level"] is not None for c in ("cyan", "magenta", "yellow")):
        result["is_color"] = True
    else:
        # Monochrome: if only black found (or none found), keep is_color False
        result["is_color"] = False

    return result

def fetch_snmp(ip: str, oid: str, community: str = "public",
               timeout: int = 2, retries: int = 1) -> str:
    async def _aget():
        safe_ip = strict_ipv4(ip)
        transport = await UdpTransportTarget.create((safe_ip, 161))

        errInd, errStat, errIdx, varBinds = await get_cmd(
            SnmpEngine(),
            CommunityData(community, mpModel=0),      # SNMPv1
            transport,
            ContextData(),
            ObjectType(ObjectIdentity(oid)),
            timeout=timeout,
            retries=retries,
        )
        if errInd:
            return f"__SNMP_ERROR__:{errInd}"
        if errStat:
            return f"__SNMP_ERROR__:{errStat.prettyPrint()} at {errIdx}"
        v = varBinds[0][1]
        return v.decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else str(v)

    try:
        return asyncio.run(_aget())
    except Exception as e:
        return f"__SNMP_ERROR__:{e}"

    
class SNMPStatusWorker(QThread):
    finished = pyqtSignal(dict)   # emits the result payload

    def __init__(self, ip, community='public', parent=None):
        super().__init__(parent)
        self.ip = ip
        self.community = community

    def run(self):
        OIDS = {
            "total_pages":  "1.3.6.1.2.1.43.10.2.1.4.1.1",  # prtMarkerLifeCount
            "toner_level":  "1.3.6.1.2.1.43.11.1.1.9.1.1",  # prtMarkerSuppliesLevel.1.1
            "cartridge_model":    "1.3.6.1.2.1.43.11.1.1.6.1.1",  # prtMarkerSuppliesDescription.1.1
            "tray1_level":  "1.3.6.1.2.1.43.8.2.1.10.1.1",  # prtInputCurrentLevel.1.1
            "tray1_maxcap": "1.3.6.1.2.1.43.8.2.1.9.1.1",   # prtInputMaxCapacity.1.1
        }
        data = {}
        for k, oid in OIDS.items():
            data[k] = fetch_snmp(self.ip, oid, self.community, timeout=3)

        # NEW: probe color supplies
        color_info = probe_supplies_colors(self.ip, self.community, max_idx=10, timeout=3)
        data["is_color_printer"] = color_info["is_color"]
        data["toners"] = color_info["colors"]  # dict: black/cyan/magenta/yellow -> {level,status,desc}
        data["supplies_raw"] = color_info["raw"]  # optional for debugging
        print("data", data)
        # print("SNMP data fetched:", data)
        self.finished.emit(data)



class LiveStatusDialog(QDialog):
    def __init__(self, ip,serial_number, community='public', parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Live Status – {ip}")
        self.ip = ip
        self.serial_number = serial_number
        self.community = community

        self.form = QFormLayout()
        self.l_total_pages = QLabel("Loading…")
        self.l_toner = QLabel("Loading…")
        self.l_cart = QLabel("Loading…")
        self.l_tray = QLabel("Loading…")

        self.form.addRow("Total Pages:", self.l_total_pages)
        self.form.addRow("Toner Level (%):", self.l_toner)
        self.form.addRow("Cartridge:", self.l_cart)
        self.form.addRow("Tray #1 (level/max):", self.l_tray)

        btn_refresh = QPushButton("Refresh")
        btn_close = QPushButton("Close")
        btn_refresh.clicked.connect(self.refresh_now)
        btn_close.clicked.connect(self.close)

        vbox = QVBoxLayout()
        vbox.addLayout(self.form)
        vbox.addWidget(btn_refresh)
        vbox.addWidget(btn_close)
        self.setLayout(vbox)

        self.worker = None
        self.refresh_now()

    def refresh_now(self):
        # reset labels
        self.l_total_pages.setText("Loading…")
        self.l_toner.setText("Loading…")
        self.l_cart.setText("Loading…")
        self.l_tray.setText("Loading…")

        self.worker = SNMPStatusWorker(self.ip, self.community, self)
        self.worker.finished.connect(self._on_data)
        self.worker.start()

    def _to_int(self, v, default):
        try: return int(v)
        except: return default

    def _on_data(self, d):
        # Normalize/interpret (same logic you used)
        total_pages = self._to_int(d.get("total_pages"), -1)
        toner = self._to_int(d.get("toner_level"), -1)
        cart = d.get("cartridge_model")

        tray_max = self._to_int(d.get("tray1_maxcap"), 250)
        tray_lvl = self._to_int(d.get("tray1_level"), -3)

        # Toner status
        if toner < 0: toner_status = "Unknown"
        elif toner == 0: toner_status = "Empty"
        elif toner < 20: toner_status = "Low"
        elif toner < 60: toner_status = "Medium"
        else: toner_status = "Full"

        # Tray
        if tray_lvl < 0:
            tray_text = f"Unknown / {tray_max}"
        elif tray_lvl == 0:
            tray_text = f"{tray_max} / {tray_max}"  # some printers use 0/100 differently
        else:
            approx = int((tray_lvl/100) * tray_max)
            tray_text = f"{approx} / {tray_max}"

        # Set labels
        self.l_total_pages.setText(str(total_pages))
        self.l_toner.setText(f"{toner} ({toner_status})" if toner >= 0 else "Unknown")
        self.l_cart.setText(str(cart))
        self.l_tray.setText(tray_text)
        payload = {
            "total_pages": total_pages,
            "toner_level": toner,
            "toner_status": toner_status,
            "cartridge_model": cart,
            "tray1_level": tray_lvl,
            "tray1_maxcap": tray_max,
            "tray1_status": "Unknown" if tray_lvl < 0 else ("Low" if tray_lvl < 20 else "OK"),
            "tray1_approx_paper_count": int((tray_lvl / 100) * tray_max) if tray_lvl >= 0 else "Unknown",
            "tray1_max_capacity": tray_max,
            "toners":d.get("toners", {}),
        }
        sending_json = {
            "serialNumber":self.serial_number,
            "totalPagesPrinted": total_pages,
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": d.get("is_color_printer", False),
            "rawPayload":payload
        }
        print("Sending data to webhook:", sending_json)
        self.send_to_webhook(sending_json)

    def send_to_webhook(self, data: dict):
        try:
            headers = {"Content-Type": "application/json"}
            response = requests.post(WEBHOOK_URL, json=data, headers=headers, timeout=5)
            print("response:", response)
            if response.status_code == 200:
                print(f"✅ Data sent successfully to webhook: {response.text}")
            else:
                print(f"❌ Failed to send data. Status: {response.status_code}, Response: {response.text}")
        except Exception as e:
            print(f"🚨 Error sending data to webhook: {e}")
        

# add a new printer dialog
class AddPrinterDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add New Printer")
        self.setup_ui()

    def setup_ui(self):
        layout = QFormLayout()

        self.name_input = QLineEdit()
        self.ip_input = QLineEdit()
        self.model_input = QLineEdit()
        self.serial_input = QLineEdit()

        layout.addRow("Printer Name:", self.name_input)
        layout.addRow("IP Address:", self.ip_input)
        layout.addRow("Model:", self.model_input)
        layout.addRow("Serial Number:", self.serial_input)

        button_layout = QHBoxLayout()
        save_btn = QPushButton("Save")
        cancel_btn = QPushButton("Cancel")

        save_btn.clicked.connect(self.accept)
        cancel_btn.clicked.connect(self.reject)

        button_layout.addWidget(save_btn)
        button_layout.addWidget(cancel_btn)
        layout.addRow(button_layout)

        self.setLayout(layout)

    def get_data(self):
        return {
            "printer_name": self.name_input.text().strip(),
            "ip_address": self.ip_input.text().strip(),
            "model": self.model_input.text().strip(),
            "serial_number": self.serial_input.text().strip()
        }


# ---------- Printers Page ----------
class PrintersPage(QWidget):
    def __init__(self):
        super().__init__()
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout()

        header = QHBoxLayout()
        self.title = QLabel("Printers")
        self.title.setStyleSheet("font-size: 18px; font-weight: 600;")
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.load_printers)

        add_btn = QPushButton("Add Printer")
        add_btn.clicked.connect(self.open_add_printer_dialog)

        header.addWidget(self.title)
        header.addStretch(1)
        header.addWidget(add_btn)
        header.addWidget(refresh_btn)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Pid","Name", "IP Adress","Model","Serial Number","Actions"])
        self.table.horizontalHeader().setStretchLastSection(True)

        layout.addLayout(header)
        layout.addWidget(self.table)
        self.setLayout(layout)

    def load_printers(self):
        """Load the printer list from the database into the table."""
        self.table.setRowCount(0)
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                # 🔁 CHANGE this query to match your real table/columns
                # For example: printers(id INTEGER, name TEXT, status TEXT)
                cur.execute("SELECT id,printer_name, ip_address,model,serial_number FROM printers ORDER BY id")
                rows = cur.fetchall()

            for r, (pid,name, ip_address, model, serial_number) in enumerate(rows):
                self.table.insertRow(r)
                self.table.setItem(r, 0, QTableWidgetItem(str(pid)))
                self.table.setItem(r, 1, QTableWidgetItem(str(name)))
                self.table.setItem(r, 2, QTableWidgetItem(ip_address))
                self.table.setItem(r, 3, QTableWidgetItem(model if model else ""))
                self.table.setItem(r, 4, QTableWidgetItem(serial_number))
            
                # Add action buttons in column 5
                self._add_action_buttons(row=r, printer_id=pid)
            


        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error",
                                f"Could not load printers.\n{e}\n\n"
                                "Make sure the 'printers' table exists and columns (id, name, status) are correct.")
    
    def _add_action_buttons(self, row: int, printer_id: int):
        """Place View/Edit/Delete buttons in the last column for the given row."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        btn_view = QPushButton("View")
        btn_status = QPushButton("Status")
        btn_edit = QPushButton("Edit")
        btn_del  = QPushButton("Delete")

        # Bind handlers with printer_id and row
        btn_view.clicked.connect(partial(self.on_view, printer_id))
        btn_status.clicked.connect(partial(self.on_status, printer_id))
        btn_edit.clicked.connect(partial(self.on_edit, printer_id))
        btn_del.clicked.connect(partial(self.on_delete, printer_id, row))

        layout.addWidget(btn_view)
        layout.addWidget(btn_status) 
        layout.addWidget(btn_edit)
        layout.addWidget(btn_del)
        layout.addStretch(1)

        self.table.setCellWidget(row, 5, container)

    def open_add_printer_dialog(self):
        dialog = AddPrinterDialog(self)
        if dialog.exec_() == QDialog.Accepted:
            data = dialog.get_data()
            try:
                with sqlite3.connect(DB_PATH) as conn:
                    cur = conn.cursor()
                    cur.execute("""
                        INSERT INTO printers (printer_name, ip_address, model, serial_number)
                        VALUES (?, ?, ?, ?)
                    """, (data["printer_name"], data["ip_address"], data["model"], data["serial_number"]))
                    conn.commit()
                QMessageBox.information(self, "Success", "Printer added successfully.")
                self.load_printers()  # Refresh table
            except sqlite3.Error as e:
                QMessageBox.critical(self, "Database Error", f"Failed to add printer.\n{e}")
    
    # ---------- Actions ----------
    def on_status(self, printer_id: int):
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("SELECT ip_address,serial_number FROM printers WHERE id = ?", (printer_id,))
                row = cur.fetchone()
            if not row:
                QMessageBox.information(self, "Not found", "Printer no longer exists.")
                self.load_printers()
                return

            ip = row[0]
            serial_number = row[1]
            # debug_ip("DB IP", ip)
            ip = strict_ipv4(ip)
            dlg = LiveStatusDialog(ip,serial_number, community="public", parent=self)
            dlg.resize(420, 260)
            dlg.exec_()

        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", str(e))

    def on_view(self, printer_id: int):
        """Simple read-only view; you can turn this into a dialog or a side panel."""
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("""
                    SELECT id, printer_name, ip_address, model, serial_number
                    FROM printers WHERE id = ?
                """, (printer_id,))
                row = cur.fetchone()

            if not row:
                QMessageBox.information(self, "Not found", "Printer no longer exists.")
                self.load_printers()
                return

            pid, name, ip_address, model, serial_number = row
            QMessageBox.information(
                self, "Printer Details",
                f"ID: {pid}\nName: {name}\nIP Address: {ip_address}\n"
                f"Model: {model}\nSerial Number: {serial_number}"
            )
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", str(e))

    def on_edit(self, printer_id: int):
        """Open an edit dialog; on save, update DB and reload table."""
        printer = None
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("""
                    SELECT id, printer_name, ip_address, model, serial_number
                    FROM printers WHERE id = ?
                """, (printer_id,))
                printer = cur.fetchone()
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", str(e))
            return

        if not printer:
            QMessageBox.information(self, "Not found", "Printer no longer exists.")
            self.load_printers()
            return

        pid, printer_name, ip_address, model, seraial_number = printer
        dlg = EditPrinterDialog(printer_name or "", ip_address or "", model or "", seraial_number or "", parent=self)
        if dlg.exec_() == QDialog.Accepted:
            new_printer_name, new_ip_address, new_model, new_serial_number = dlg.values()
            try:
                with sqlite3.connect(DB_PATH) as conn:
                    cur = conn.cursor()
                    cur.execute("""
                        UPDATE printers
                           SET printer_name = ?, ip_address = ?, model = ?, serial_number = ?
                         WHERE id = ?
                    """, (new_printer_name, new_ip_address, new_model, new_serial_number, printer_id))
                    conn.commit()
                self.load_printers()
            except sqlite3.OperationalError as e:
                QMessageBox.warning(self, "Database Error", str(e))

    def on_delete(self, printer_id: int, row_index: int):
        """Confirm and delete; then either remove row or reload."""
        confirm = QMessageBox.question(
            self, "Delete printer",
            f"Are you sure you want to delete printer ID {printer_id}?",
            QMessageBox.Yes | QMessageBox.No
        )
        if confirm != QMessageBox.Yes:
            return

        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("DELETE FROM printers WHERE id = ?", (printer_id,))
                conn.commit()
            # Either remove just this row…
            # self.table.removeRow(row_index)
            # …or reload to reflect DB truth:
            self.load_printers()
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", str(e))






class EditPrinterDialog(QDialog):
    def __init__(self, name: str, status: str, location: str, ipaddr: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Printer")
        layout = QFormLayout(self)

        self.name_edit = QLineEdit(name)
        self.status_edit = QLineEdit(status)
        self.location_edit = QLineEdit(location)
        self.ip_edit = QLineEdit(ipaddr)

        layout.addRow("Name:", self.name_edit)
        layout.addRow("IP Address:", self.status_edit)
        layout.addRow("Model:", self.location_edit)
        layout.addRow("Serial Number:", self.ip_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self):
        return (
            self.name_edit.text().strip(),
            self.status_edit.text().strip(),
            self.location_edit.text().strip(),
            self.ip_edit.text().strip(),
        )


# ---------- Auth (Register/Login Tabs) ----------
class AuthApp(QWidget):
    # Signal to notify the main window that a user has logged in
    logged_in = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Register & Login")
        self.setGeometry(200, 200, 360, 320)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout()

        tabs = QTabWidget()
        tabs.addTab(self.register_tab_ui(), "Register")
        tabs.addTab(self.login_tab_ui(), "Login")

        layout.addWidget(tabs)
        self.setLayout(layout)

    def register_tab_ui(self):
        tab = QWidget()
        layout = QFormLayout()

        self.reg_username = QLineEdit()
        self.reg_password = QLineEdit()
        self.reg_password.setEchoMode(QLineEdit.Password)
        register_btn = QPushButton("Register")
        register_btn.clicked.connect(self.register_user)

        layout.addRow("Username:", self.reg_username)
        layout.addRow("Password:", self.reg_password)
        layout.addRow(register_btn)

        tab.setLayout(layout)
        return tab

    def register_user(self):
        username = self.reg_username.text().strip()
        password = self.reg_password.text().strip()

        if not username or not password:
            QMessageBox.warning(self, "Input Error", "Please fill all fields.")
            return

        hashed_pw = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode('utf-8')
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS user_model (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT UNIQUE NOT NULL,
                        password TEXT NOT NULL
                    )
                """)
                cursor.execute("INSERT INTO user_model (username, password) VALUES (?, ?)",
                               (username, hashed_pw))
                conn.commit()

            QMessageBox.information(self, "Success", "User registered successfully.")
            self.reg_username.clear()
            self.reg_password.clear()
        except sqlite3.IntegrityError:
            QMessageBox.warning(self, "Error", "Username already exists.")
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", f"Database is locked or unavailable.\n{e}")

    def login_tab_ui(self):
        tab = QWidget()
        layout = QFormLayout()

        self.login_username = QLineEdit()
        self.login_password = QLineEdit()
        self.login_password.setEchoMode(QLineEdit.Password)
        login_btn = QPushButton("Login")
        login_btn.clicked.connect(self.login_user)

        layout.addRow("Username:", self.login_username)
        layout.addRow("Password:", self.login_password)
        layout.addRow(login_btn)

        tab.setLayout(layout)
        return tab

    def login_user(self):
        username = self.login_username.text().strip()
        password = self.login_password.text().strip()

        if not username or not password:
            QMessageBox.warning(self, "Input Error", "Please fill all fields.")
            return

        try:
            with sqlite3.connect(DB_PATH) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT password FROM user_model WHERE username = ?", (username,))
                result = cursor.fetchone()

            if result and bcrypt.checkpw(password.encode(), result[0].encode('utf-8')):
                QMessageBox.information(self, "Success", "Login successful.")
                # 🔑 Tell MainWindow to switch to Printers page
                self.logged_in.emit(username)
            else:
                QMessageBox.warning(self, "Error", "Invalid username or password.")
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", f"Database is locked or unavailable.\n{e}")


# ---------- Main Window with Stacked Pages ----------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Printer Manager")
        self.resize(640, 460)

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        # Pages
        self.auth_page = AuthApp()
        self.printers_page = self._wrap_printers_page_with_header()

        self.stack.addWidget(self.auth_page)       # index 0
        self.stack.addWidget(self.printers_page)   # index 1

        # Connect signals
        self.auth_page.logged_in.connect(self.on_logged_in)

        # Check session and set initial page
        if self.is_logged_in():
            username = self.get_saved_username()
            self.welcome_label.setText(f"Welcome, {username}")
            self.printers.load_printers()
            self.stack.setCurrentIndex(1)
        else:
            self.stack.setCurrentIndex(0)

    def _wrap_printers_page_with_header(self):
        """
        Add a small header with 'Welcome, <user>' and 'Logout' above the PrintersPage.
        """
        container = QWidget()
        vbox = QVBoxLayout(container)

        # Header
        header = QHBoxLayout()
        self.welcome_label = QLabel("Welcome")
        logout_btn = QPushButton("Logout")
        logout_btn.clicked.connect(self.logout)

        header.addWidget(self.welcome_label)
        header.addStretch(1)
        header.addWidget(logout_btn)

        # Printers content
        self.printers = PrintersPage()

        vbox.addLayout(header)
        vbox.addWidget(self.printers)
        container.setLayout(vbox)
        return container

    def on_logged_in(self, username: str):
        self.welcome_label.setText(f"Welcome, {username}")
        # Load printers every time we land on this page
        self.printers.load_printers()
        self.save_session(username)

        try:
           install_hourly_job()
        except Exception as e:
            QMessageBox.warning(self, "Background Scheduler", f"Could not install hourly task:\n{e}")


        self.stack.setCurrentIndex(1)  # Switch to Printers page

    def logout(self):
        # Clear login fields (optional)
        self.auth_page.login_username.clear()
        self.auth_page.login_password.clear()
        try:
            uninstall_hourly_job()
        except Exception:
            pass
        self.clear_session()
        self.stack.setCurrentIndex(0)  # Back to auth page

    # Session Handling Functions
    def save_session(self, username: str):
        with open(SESSION_FILE, "w") as f:
            f.write(username)

    def clear_session(self):
        if os.path.exists(SESSION_FILE):
            os.remove(SESSION_FILE)

    def is_logged_in(self):
        return os.path.exists(SESSION_FILE)

    def get_saved_username(self):
        try:
            with open(SESSION_FILE, "r") as f:
                return f.read().strip()
        except FileNotFoundError:
            return "User"


# ---------- App bootstrap ----------
def main():
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
