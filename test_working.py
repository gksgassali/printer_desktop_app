# import sys
# import sqlite3
# import bcrypt
# import socket
# from functools import partial
# from PyQt5.QtCore import pyqtSignal, Qt, QThread
# from PyQt5.QtWidgets import (
#     QApplication, QWidget, QMainWindow, QVBoxLayout, QFormLayout, QTabWidget,
#     QLineEdit, QPushButton, QMessageBox, QLabel, QTableWidget, QTableWidgetItem,
#     QHBoxLayout, QStackedWidget, QDialog, QDialogButtonBox
# )
# from pathlib import Path
# import platform, subprocess, os
# import asyncio
# import warnings
# import getpass
# import requests
# import json
# from pysnmp.hlapi.v3arch.asyncio import (
#     SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
#     ObjectType, ObjectIdentity, get_cmd,
# )
# import ipaddress, unicodedata
# import argparse
# from register_login import SNMPStatusWorker,MainWindow
# # --- Start of Combined Code ---

# APP_NAME = "PrinterManager"
# SESSION_FILE = "session.txt"
# WEBHOOK_URL = "https://dev-gateway.onzitr.com/api/customer/Product/InsertPrinterStats"

# def is_frozen() -> bool:
#     return getattr(sys, "frozen", False)

# def app_data_dir() -> Path:
#     base = Path(os.getenv("LOCALAPPDATA", Path.home()))
#     p = base / APP_NAME
#     p.mkdir(parents=True, exist_ok=True)
#     return p

# def resource_path(rel: str) -> Path:
#     base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
#     return (base / rel).resolve()

# if is_frozen():
#     DATA_DIR = app_data_dir()
# else:
#     DATA_DIR = Path(__file__).parent.resolve()

# DB_PATH = DATA_DIR / "printer_data.db"

# def ensure_db_seeded():
#     if DB_PATH.exists():
#         return
#     seed = resource_path("printer_data.db")
#     if seed.exists():
#         DB_PATH.write_bytes(seed.read_bytes())
#         return

#     with sqlite3.connect(DB_PATH) as conn:
#         cur = conn.cursor()
#         cur.execute("""
#             CREATE TABLE IF NOT EXISTS printers (
#                 id INTEGER PRIMARY KEY,
#                 printer_name TEXT NOT NULL,
#                 ip_address TEXT NOT NULL,
#                 model TEXT NOT NULL,
#                 serial_number TEXT NOT NULL
#             )
#         """)
#         cur.execute("""
#             CREATE TABLE IF NOT EXISTS user_model (
#                 id INTEGER PRIMARY KEY AUTOINCREMENT,
#                 username TEXT UNIQUE NOT NULL,
#                 password TEXT NOT NULL
#             )
#         """)
#         conn.commit()

# ensure_db_seeded()

# def send_to_webhook(data: dict):
#     try:
#         headers = {"Content-Type": "application/json"}
#         response = requests.post(WEBHOOK_URL, json=data, headers=headers, timeout=10)
#         response.raise_for_status()
#         print(f"✅ Data sent successfully to webhook. Status: {response.status_code}")
#     except requests.exceptions.RequestException as e:
#         print(f"🚨 Error sending data to webhook: {e}")
        
# # --- New function to run for scheduled task ---
# def run_snmp_collection():
#     """
#     Function to be called by the scheduled task.
#     Iterates through all registered printers and sends data to the webhook.
#     """
#     print("Starting scheduled SNMP collection...")
#     try:
#         with sqlite3.connect(DB_PATH) as conn:
#             cur = conn.cursor()
#             cur.execute("SELECT ip_address, serial_number FROM printers")
#             printers = cur.fetchall()

#         if not printers:
#             print("No printers registered. Exiting.")
#             return

#         for ip, serial_number in printers:
#             print(f"Probing printer at {ip} (Serial: {serial_number})...")
            
#             # Use the existing SNMP logic
#             worker = SNMPStatusWorker(ip, 'public')
#             worker.finished.connect(
#                 partial(on_snmp_data_received, serial_number)
#             )
#             worker.run() # Run synchronously for the script
#             print("-" * 20)

#     except Exception as e:
#         print(f"An error occurred during SNMP collection: {e}")
        
# def on_snmp_data_received(serial_number, d):
#     """Callback to process SNMP data and send it."""
#     try:
#         total_pages = int(d.get("total_pages", -1))
#         toner = int(d.get("toner_level", -1))
#         is_color_printer = d.get("is_color_printer", False)
#         toners = d.get("toners", {})

#         sending_json = {
#             "serialNumber": serial_number,
#             "totalPagesPrinted": total_pages,
#             "isColorPrinter": is_color_printer,
#             "blackTonerLevel": int(toners.get("black", {}).get("level", -1)),
#             "cyanTonerLevel": int(toners.get("cyan", {}).get("level", -1)),
#             "magentaTonerLevel": int(toners.get("magenta", {}).get("level", -1)),
#             "yellowTonerLevel": int(toners.get("yellow", {}).get("level", -1)),
#             "rawPayload": d,
#         }
#         send_to_webhook(sending_json)
        
#     except Exception as e:
#         print(f"Error processing data for {serial_number}: {e}")


# def install_hourly_job(job_name="PrinterSNMPHourly"):
#     try:
#         python_exe = sys.executable
#         # The script path is the path to THIS file itself
#         script_path = str(Path(__file__).resolve())
#         log_path = Path.home() / f".{job_name}.log"

#         if "windows" in platform.system().lower():
#             # Use this single executable and pass an argument
#             cmd = f'"{python_exe}" "{script_path}" --run-collector'
            
#             bat = (
#                 "@echo off\r\n"
#                 f'echo [%DATE% %TIME%] Starting >> "{log_path}"\r\n'
#                 f'powershell -NoProfile -Command "& {cmd} >> \'{log_path}\' 2>&1"\r\n'
#                 "echo [%DATE% %TIME%] Completed >> \"{log_path}\"\r\n"
#             )
#             launcher_dir = Path(os.getenv("LOCALAPPDATA", Path.home())) / "PrinterSNMP"
#             launcher_dir.mkdir(parents=True, exist_ok=True)
#             launcher_bat = launcher_dir / "run_collector.bat"
#             launcher_bat.write_text(bat, encoding="utf-8")

#             uname = os.environ.get("USERNAME", getpass.getuser())
#             subprocess.run([
#                 "schtasks", "/Create", "/F",
#                 "/TN", job_name,
#                 "/SC", "MINUTE", "/MO", "2",
#                 "/TR", str(launcher_bat),
#                 "/RU", uname,
#                 "/IT",
#                 "/RL", "LIMITED",
#             ], check=True)

#             print(f"✔ Scheduler installed. Log: {log_path}")

#         else:
#             cmd = f'"{sys.executable}" "{script_path}" --run-collector --db "{DB_PATH}" --webhook "{WEBHOOK_URL}"'
#             cron_line = f'0 * * * * {cmd} # {job_name}'
#             res = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
#             existing = res.stdout if res.returncode == 0 else ""
#             new_lines = [ln for ln in existing.splitlines() if job_name not in ln]
#             new_lines.append(cron_line)
#             blob = "\n".join(new_lines) + "\n"
#             p = subprocess.Popen(["crontab", "-"], stdin=subprocess.PIPE, text=True)
#             p.communicate(blob)
#             if p.returncode != 0:
#                 raise RuntimeError("Failed to write crontab")

#     except Exception as e:
#         print(f"Error creating scheduler: {e}")
#         raise RuntimeError(f"Failed to create scheduler: {e}")

# # The rest of the SNMP and GUI classes follow...
# # (Paste all the other classes and functions you provided here)

# # ... (Paste all of your original code here, from `strict_ipv4` to `EditPrinterDialog` etc.) ...

# # --- Main entry point ---
# if __name__ == '__main__':
#     parser = argparse.ArgumentParser(description="Printer Manager Application")
#     parser.add_argument(
#         "--run-collector",
#         action="store_true",
#         help="Run the SNMP collection process silently."
#     )
#     args = parser.parse_args()

#     if args.run_collector:
#         run_snmp_collection()
#     else:
#         # GUI application starts here
#         app = QApplication(sys.argv)
#         main_win = MainWindow()
#         main_win.show()
#         sys.exit(app.exec_())

import sys
import sqlite3
import bcrypt
import socket
from functools import partial
from PyQt5.QtCore import pyqtSignal, Qt, QThread
from PyQt5.QtWidgets import (
    QApplication, QWidget, QMainWindow, QVBoxLayout, QFormLayout, QTabWidget,
    QLineEdit, QPushButton, QMessageBox, QLabel, QTableWidget, QTableWidgetItem,
    QHBoxLayout, QStackedWidget, QDialog, QDialogButtonBox, QSizePolicy
)
from pathlib import Path
import platform, subprocess, os, asyncio
import warnings
import getpass
import requests
import json
from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
    ObjectType, ObjectIdentity, get_cmd,
)
import ipaddress, unicodedata
import argparse

# Suppress experimental feature warnings from pysnmp
warnings.filterwarnings(
    "ignore",
    message="Experimental SNMPv1 support",
    category=UserWarning,
    module=r"puresnmp_plugins\..*"
)

# --- App Configuration & File Paths ---
APP_NAME = "PrinterManager"
SESSION_FILE = "session.txt"
WEBHOOK_URL = "https://dev-gateway.onzitr.com/api/customer/Product/InsertPrinterStats"

def is_frozen() -> bool:
    """Checks if the application is running as a PyInstaller executable."""
    return getattr(sys, "frozen", False)

def app_data_dir() -> Path:
    """Returns a platform-independent path for app data storage."""
    base = Path(os.getenv("LOCALAPPDATA", Path.home()))
    p = base / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p

def resource_path(rel: str) -> Path:
    """
    Returns the absolute path to a resource file.
    Works for both development and a bundled PyInstaller executable.
    """
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return (base / rel).resolve()

# Determine the database path
if is_frozen():
    DATA_DIR = app_data_dir()
else:
    DATA_DIR = Path(__file__).parent.resolve()

DB_PATH = DATA_DIR / "printer_data.db"

def ensure_db_seeded():
    """
    Ensures the database exists and has the correct schema.
    Creates a new DB file if it's missing.
    """
    if DB_PATH.exists():
        return
    
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS printers (
                id INTEGER PRIMARY KEY,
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
        # Add a default admin user if the table is empty
        cur.execute("SELECT COUNT(*) FROM user_model")
        if cur.fetchone()[0] == 0:
            default_password = bcrypt.hashpw("admin".encode('utf-8'), bcrypt.gensalt())
            cur.execute("INSERT INTO user_model (username, password) VALUES (?, ?)", ("admin", default_password))
        conn.commit()

# Ensure the database is ready on startup
ensure_db_seeded()

# --- SNMP Data Fetching Logic ---
OID_DESC_BASE = "1.3.6.1.2.1.43.11.1.1.6.1"
OID_LEVEL_BASE = "1.3.6.1.2.1.43.11.1.1.9.1"

def strict_ipv4(ip_raw: object) -> str:
    """
    Validates and normalizes an input string to a strict IPv4 address format.
    Raises a ValueError on invalid input.
    """
    s = str(ip_raw)
    s = unicodedata.normalize("NFKC", s).replace("\x00", "").strip()
    s = "".join(ch for ch in s if (ch.isdigit() or ch == "."))
    ipaddress.IPv4Address(s)
    return s

def _to_int(val, default=None):
    """Safely converts a value to an integer, returning a default on error."""
    try:
        return int(val)
    except (ValueError, TypeError):
        return default

def _classify_color(desc: str) -> str | None:
    """Identifies the color of a toner cartridge from its description."""
    if not desc: return None
    d = desc.lower()
    if "black" in d or d.endswith(" k") or " bk" in d: return "black"
    if "cyan" in d or d.endswith(" c") or " c " in d: return "cyan"
    if "magenta" in d or d.endswith(" m") or " m " in d: return "magenta"
    if "yellow" in d or d.endswith(" y") or " y " in d: return "yellow"
    return None

def fetch_snmp(ip: str, oid: str, community: str = "public",
               timeout: int = 2, retries: int = 1) -> str:
    """
    Fetches a single SNMP OID value asynchronously.
    Returns the value as a string or an error message.
    """
    async def _aget():
        safe_ip = strict_ipv4(ip)
        transport = await UdpTransportTarget.create((safe_ip, 161))

        errInd, errStat, errIdx, varBinds = await get_cmd(
            SnmpEngine(),
            CommunityData(community, mpModel=0),
            transport,
            ContextData(),
            ObjectType(ObjectIdentity(oid)),
            timeout=timeout,
            retries=retries,
        )
        if errInd: return f"__SNMP_ERROR__:{errInd}"
        if errStat: return f"__SNMP_ERROR__:{errStat.prettyPrint()} at {errIdx}"
        v = varBinds[0][1]
        return v.decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else str(v)

    try:
        return asyncio.run(_aget())
    except Exception as e:
        return f"__SNMP_ERROR__:{e}"

def probe_supplies_colors(ip: str, community: str = "public", max_idx: int = 10, timeout: int = 3):
    """
    Probes for toner/ink supplies and their levels, identifying colors.
    Returns a structured dictionary of results.
    """
    result = {
        "is_color": False,
        "colors": {
            "black":   {"level": -1, "status": "Unknown", "desc": None},
            "cyan":    {"level": -1, "status": "Unknown", "desc": None},
            "magenta": {"level": -1, "status": "Unknown", "desc": None},
            "yellow":  {"level": -1, "status": "Unknown", "desc": None},
        },
        "raw": []
    }
    has_color_toner = False
    for idx in range(1, max_idx + 1):
        desc_oid = f"{OID_DESC_BASE}.{idx}"
        level_oid = f"{OID_LEVEL_BASE}.{idx}"
        desc = fetch_snmp(ip, desc_oid, community, timeout=timeout)
        level = fetch_snmp(ip, level_oid, community, timeout=timeout)
        
        if "__SNMP_ERROR__" in desc and "__SNMP_ERROR__" in level:
            continue
            
        level_int = _to_int(level, -1)
        desc_str = desc if "__SNMP_ERROR__" not in desc else None
        
        result["raw"].append({"idx": idx, "desc": desc_str, "level": level_int})
        
        color = _classify_color(desc_str)
        if color:
            result["colors"][color]["level"] = level_int
            result["colors"][color]["desc"] = desc_str
            if color != "black": has_color_toner = True
            
    result["is_color"] = has_color_toner
    return result

def send_to_webhook(data: dict):
    """Sends a JSON payload to the configured webhook URL."""
    try:
        headers = {"Content-Type": "application/json"}
        response = requests.post(WEBHOOK_URL, json=data, headers=headers, timeout=10)
        response.raise_for_status()
        print(f"✅ Data sent successfully. Status: {response.status_code}")
    except requests.exceptions.RequestException as e:
        print(f"🚨 Error sending data to webhook: {e}")

# --- Background Task & Scheduler Setup ---

def run_snmp_collection():
    """
    The core logic for the scheduled task.
    This function iterates through all registered printers and sends their
    SNMP data to the webhook. It is designed to run silently.
    """
    print("Starting scheduled SNMP collection...")
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cur = conn.cursor()
            cur.execute("SELECT ip_address, serial_number FROM printers")
            printers = cur.fetchall()
            
        if not printers:
            print("No printers registered. Exiting.")
            return

        for ip, serial_number in printers:
            print(f"Probing printer at {ip} (Serial: {serial_number})...")
            
            OIDS = {
                "total_pages":  "1.3.6.1.2.1.43.10.2.1.4.1.1",
                "cartridge_model": "1.3.6.1.2.1.43.11.1.1.6.1.1",
                "tray1_level":  "1.3.6.1.2.1.43.8.2.1.10.1.1",
                "tray1_maxcap": "1.3.6.1.2.1.43.8.2.1.9.1.1",
            }
            data = {}
            for k, oid in OIDS.items():
                data[k] = fetch_snmp(ip, oid)
            
            color_info = probe_supplies_colors(ip)
            data["is_color_printer"] = color_info["is_color"]
            data["toners"] = color_info["colors"]
            data["supplies_raw"] = color_info["raw"]
            
            payload = {
                "serialNumber": serial_number,
                "totalPagesPrinted": _to_int(data.get("total_pages"), -1),
                "isColorPrinter": data.get("is_color_printer", False),
                "blackTonerLevel": data["toners"]["black"]["level"],
                "cyanTonerLevel": data["toners"]["cyan"]["level"],
                "magentaTonerLevel": data["toners"]["magenta"]["level"],
                "yellowTonerLevel": data["toners"]["yellow"]["level"],
                "rawPayload": data,
            }
            
            send_to_webhook(payload)
            print("-" * 20)

    except Exception as e:
        print(f"An error occurred during SNMP collection: {e}")

def install_hourly_job(job_name="PrinterSNMPHourly"):
    """
    Registers a scheduled task to run this script in collector mode.
    """
    try:
        python_exe = sys.executable
        script_path = str(Path(__file__).resolve())
        log_path = Path.home() / f".{job_name}.log"

        if "windows" in platform.system().lower():
            cmd = f'"{python_exe}" "{script_path}" --run-collector'
            
            bat = (
                "@echo off\r\n"
                f'echo [%DATE% %TIME%] Starting >> "{log_path}"\r\n'
                f'powershell -NoProfile -Command "& {cmd} >> \'{log_path}\' 2>&1"\r\n'
                "echo [%DATE% %TIME%] Completed >> \"{log_path}\"\r\n"
            )
            launcher_dir = Path(os.getenv("LOCALAPPDATA", Path.home())) / "PrinterSNMP"
            launcher_dir.mkdir(parents=True, exist_ok=True)
            launcher_bat = launcher_dir / "run_collector.bat"
            launcher_bat.write_text(bat, encoding="utf-8")

            uname = os.environ.get("USERNAME", getpass.getuser())
            subprocess.run([
                "schtasks", "/Create", "/F",
                "/TN", job_name,
                "/SC", "MINUTE", "/MO", "2",
                "/TR", str(launcher_bat),
                "/RU", uname,
                "/IT",
                "/RL", "LIMITED",
            ], check=True)

            print(f"✔ Scheduled task '{job_name}' created.")

        else:
            cmd = f'"{sys.executable}" "{script_path}" --run-collector'
            cron_line = f'*/5 * * * * {cmd} # {job_name}'
            res = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
            existing = res.stdout if res.returncode == 0 else ""
            new_lines = [ln for ln in existing.splitlines() if job_name not in ln]
            new_lines.append(cron_line)
            blob = "\n".join(new_lines) + "\n"
            p = subprocess.Popen(["crontab", "-"], stdin=subprocess.PIPE, text=True)
            p.communicate(blob.encode('utf-8'))
            if p.returncode != 0:
                raise RuntimeError("Failed to write crontab")
            print(f"✔ Crontab task '{job_name}' created.")

    except Exception as e:
        QMessageBox.critical(None, "Scheduler Error", f"Failed to install scheduler: {e}")
        raise RuntimeError(f"Failed to create scheduler: {e}")

# --- PyQt5 GUI Classes ---

class LiveStatusDialog(QDialog):
    def __init__(self, ip, serial_number, community='public', parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Live Status – {ip}")
        self.ip = ip
        self.serial_number = serial_number
        self.community = community
        self.setup_ui()
        self.worker = None
        self.refresh_now()

    def setup_ui(self):
        self.form = QFormLayout()
        self.l_total_pages = QLabel("Loading…")
        self.l_toner_b = QLabel("Loading…")
        self.l_toner_c = QLabel("Loading…")
        self.l_toner_m = QLabel("Loading…")
        self.l_toner_y = QLabel("Loading…")
        self.l_cart = QLabel("Loading…")
        self.l_tray = QLabel("Loading…")

        self.form.addRow("Total Pages:", self.l_total_pages)
        self.form.addRow("Black Toner Level:", self.l_toner_b)
        self.form.addRow("Cyan Toner Level:", self.l_toner_c)
        self.form.addRow("Magenta Toner Level:", self.l_toner_m)
        self.form.addRow("Yellow Toner Level:", self.l_toner_y)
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
        self.resize(500, 300)

    def refresh_now(self):
        self.l_total_pages.setText("Loading…")
        self.l_toner_b.setText("Loading…")
        self.l_toner_c.setText("Loading…")
        self.l_toner_m.setText("Loading…")
        self.l_toner_y.setText("Loading…")
        self.l_cart.setText("Loading…")
        self.l_tray.setText("Loading…")

        self.worker = SNMPStatusWorker(self.ip, self.community, self)
        self.worker.finished.connect(self._on_data)
        self.worker.start()

    def _to_int(self, v, default):
        try: return int(v)
        except: return default

    def _on_data(self, d):
        total_pages = _to_int(d.get("total_pages"), -1)
        cart = d.get("cartridge_model")
        tray_max = _to_int(d.get("tray1_maxcap"), 250)
        tray_lvl = _to_int(d.get("tray1_level"), -1)

        tray_text = f"{tray_lvl} / {tray_max}" if tray_lvl >= 0 else "Unknown"

        self.l_total_pages.setText(str(total_pages))
        self.l_cart.setText(str(cart))
        self.l_tray.setText(tray_text)
        
        toners = d.get("toners", {})
        self.l_toner_b.setText(f"{toners['black']['level']}%")
        self.l_toner_c.setText(f"{toners['cyan']['level']}%")
        self.l_toner_m.setText(f"{toners['magenta']['level']}%")
        self.l_toner_y.setText(f"{toners['yellow']['level']}%")

        payload = {
            "serialNumber": self.serial_number,
            "totalPagesPrinted": total_pages,
            "isColorPrinter": d.get("is_color_printer", False),
            "blackTonerLevel": toners["black"]["level"],
            "cyanTonerLevel": toners["cyan"]["level"],
            "magentaTonerLevel": toners["magenta"]["level"],
            "yellowTonerLevel": toners["yellow"]["level"],
            "rawPayload": d,
        }
        send_to_webhook(payload)

class SNMPStatusWorker(QThread):
    finished = pyqtSignal(dict)

    def __init__(self, ip, community='public', parent=None):
        super().__init__(parent)
        self.ip = ip
        self.community = community

    def run(self):
        OIDS = {
            "total_pages":  "1.3.6.1.2.1.43.10.2.1.4.1.1",
            "cartridge_model": "1.3.6.1.2.1.43.11.1.1.6.1.1",
            "tray1_level":  "1.3.6.1.2.1.43.8.2.1.10.1.1",
            "tray1_maxcap": "1.3.6.1.2.1.43.8.2.1.9.1.1",
        }
        data = {}
        for k, oid in OIDS.items():
            data[k] = fetch_snmp(self.ip, oid, self.community)
        
        color_info = probe_supplies_colors(self.ip, self.community)
        data["is_color_printer"] = color_info["is_color"]
        data["toners"] = color_info["colors"]
        data["supplies_raw"] = color_info["raw"]
        
        self.finished.emit(data)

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

class EditPrinterDialog(QDialog):
    def __init__(self, printer_data, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Printer")
        self.printer_data = printer_data
        self.setup_ui()

    def setup_ui(self):
        layout = QFormLayout()
        self.name_input = QLineEdit(self.printer_data["printer_name"])
        self.ip_input = QLineEdit(self.printer_data["ip_address"])
        self.model_input = QLineEdit(self.printer_data["model"])
        self.serial_input = QLineEdit(self.printer_data["serial_number"])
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
            "id": self.printer_data["id"],
            "printer_name": self.name_input.text().strip(),
            "ip_address": self.ip_input.text().strip(),
            "model": self.model_input.text().strip(),
            "serial_number": self.serial_input.text().strip()
        }

class PrintersPage(QWidget):
    def __init__(self):
        super().__init__()
        self.setup_ui()
        self.load_printers()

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
        self.table.setHorizontalHeaderLabels(["Pid", "Name", "IP Address", "Model", "Serial Number", "Actions"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnHidden(0, True) # Hide the ID column
        layout.addLayout(header)
        layout.addWidget(self.table)
        self.setLayout(layout)

    def load_printers(self):
        self.table.setRowCount(0)
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("SELECT id, printer_name, ip_address, model, serial_number FROM printers ORDER BY id")
                rows = cur.fetchall()
            for r, (pid, name, ip_address, model, serial_number) in enumerate(rows):
                self.table.insertRow(r)
                self.table.setItem(r, 0, QTableWidgetItem(str(pid)))
                self.table.setItem(r, 1, QTableWidgetItem(str(name)))
                self.table.setItem(r, 2, QTableWidgetItem(ip_address))
                self.table.setItem(r, 3, QTableWidgetItem(model if model else ""))
                self.table.setItem(r, 4, QTableWidgetItem(serial_number))
                self._add_action_buttons(row=r, printer_id=pid)
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", f"Could not load printers.\n{e}")
    
    def _add_action_buttons(self, row: int, printer_id: int):
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        btn_view = QPushButton("View")
        btn_status = QPushButton("Status")
        btn_edit = QPushButton("Edit")
        btn_del = QPushButton("Delete")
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
                self.load_printers()
            except sqlite3.Error as e:
                QMessageBox.critical(self, "Database Error", f"Failed to add printer.\n{e}")
    
    def on_status(self, printer_id: int):
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("SELECT ip_address, serial_number FROM printers WHERE id = ?", (printer_id,))
                row = cur.fetchone()
            if not row:
                QMessageBox.information(self, "Not found", "Printer no longer exists.")
                self.load_printers()
                return
            ip, serial_number = row
            dlg = LiveStatusDialog(ip, serial_number, community="public", parent=self)
            dlg.exec_()
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", str(e))

    def on_view(self, printer_id: int):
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
        printer_data = {
            "id": printer[0],
            "printer_name": printer[1],
            "ip_address": printer[2],
            "model": printer[3],
            "serial_number": printer[4]
        }
        dlg = EditPrinterDialog(printer_data, self)
        if dlg.exec_() == QDialog.Accepted:
            updated_data = dlg.get_data()
            try:
                with sqlite3.connect(DB_PATH) as conn:
                    cur = conn.cursor()
                    cur.execute("""
                        UPDATE printers
                        SET printer_name = ?, ip_address = ?, model = ?, serial_number = ?
                        WHERE id = ?
                    """, (updated_data["printer_name"], updated_data["ip_address"],
                          updated_data["model"], updated_data["serial_number"], updated_data["id"]))
                    conn.commit()
                QMessageBox.information(self, "Success", "Printer updated successfully.")
                self.load_printers()
            except sqlite3.Error as e:
                QMessageBox.critical(self, "Database Error", f"Failed to update printer.\n{e}")

    def on_delete(self, printer_id: int, row: int):
        reply = QMessageBox.question(self, "Delete Printer",
            "Are you sure you want to delete this printer?",
            QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            try:
                with sqlite3.connect(DB_PATH) as conn:
                    cur = conn.cursor()
                    cur.execute("DELETE FROM printers WHERE id = ?", (printer_id,))
                    conn.commit()
                self.table.removeRow(row)
                QMessageBox.information(self, "Success", "Printer deleted.")
            except sqlite3.Error as e:
                QMessageBox.critical(self, "Database Error", f"Failed to delete printer.\n{e}")

class LoginWindow(QMainWindow):
    login_successful = pyqtSignal()
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Login")
        self.setFixedSize(300, 150)
        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.setup_ui()
        self.show()

    def setup_ui(self):
        layout = QFormLayout()
        self.username_input = QLineEdit()
        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.Password)
        self.login_button = QPushButton("Login")
        
        layout.addRow("Username:", self.username_input)
        layout.addRow("Password:", self.password_input)
        layout.addRow(self.login_button)
        
        self.login_button.clicked.connect(self.check_login)
        
        self.central_widget.setLayout(layout)
        
    def check_login(self):
        username = self.username_input.text()
        password = self.password_input.text()
        
        if not username or not password:
            QMessageBox.warning(self, "Error", "Username and password cannot be empty.")
            return

        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("SELECT password FROM user_model WHERE username = ?", (username,))
                user = cur.fetchone()
                
            if user:
                hashed_password = user[0]
                if bcrypt.checkpw(password.encode('utf-8'), hashed_password):
                    # Create a session file
                    Path(SESSION_FILE).touch()
                    self.login_successful.emit()
                    self.close()
                    return
            
            QMessageBox.warning(self, "Error", "Invalid username or password.")
            
        except sqlite3.Error as e:
            QMessageBox.critical(self, "Database Error", f"Database error during login: {e}")

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(800, 600)
        self.central_widget = QStackedWidget()
        self.setCentralWidget(self.central_widget)
        self.printers_page = PrintersPage()
        self.central_widget.addWidget(self.printers_page)
        self.central_widget.setCurrentWidget(self.printers_page)
        self.setup_menu()

    def setup_menu(self):
        menu_bar = self.menuBar()
        file_menu = menu_bar.addMenu("File")
        install_action = file_menu.addAction("Install Scheduler")
        install_action.triggered.connect(self.install_scheduler)
        
        logout_action = file_menu.addAction("Logout")
        logout_action.triggered.connect(self.logout)

    def install_scheduler(self):
        try:
            install_hourly_job()
            QMessageBox.information(self, "Success", "Scheduler installed successfully!")
        except RuntimeError as e:
            QMessageBox.critical(self, "Error", f"Failed to install scheduler: {e}")

    def logout(self):
        if Path(SESSION_FILE).exists():
            Path(SESSION_FILE).unlink()
        self.close()
        # Relaunch the application to show the login window
        os.execl(sys.executable, sys.executable, *sys.argv)

# --- Main Application Entry Point ---

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Printer Manager Application")
    parser.add_argument(
        "--run-collector",
        action="store_true",
        help="Run the SNMP collection process silently."
    )
    args = parser.parse_args()

    if args.run_collector:
        run_snmp_collection()
    else:
        app = QApplication(sys.argv)
        if Path(SESSION_FILE).exists():
            main_win = MainWindow()
            main_win.show()
        else:
            login_win = LoginWindow()
            login_win.login_successful.connect(lambda: MainWindow().show())
        
        sys.exit(app.exec_())