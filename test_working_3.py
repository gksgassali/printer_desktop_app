import sys
import sqlite3
import bcrypt
import socket
from functools import partial
from PyQt5.QtCore import pyqtSignal, Qt, QThread
from PyQt5.QtWidgets import (
    QApplication, QWidget, QMainWindow, QVBoxLayout, QFormLayout, QTabWidget,
    QLineEdit, QPushButton, QMessageBox, QLabel, QTableWidget, QTableWidgetItem,
    QHBoxLayout, QStackedWidget, QDialog, QDialogButtonBox
)
from pathlib import Path
import platform, subprocess, sys as _sys, os
import asyncio
import warnings
import getpass
import argparse, time, json, requests
from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
    ObjectType, ObjectIdentity, get_cmd,
)
import ipaddress, unicodedata

warnings.filterwarnings(
    "ignore",
    message="Experimental SNMPv1 support",
    category=UserWarning,
    module=r"puresnmp_plugins\..*"
)

# ------------------------------
# Constants & paths
# ------------------------------
SESSION_FILE = "session.txt"
WEBHOOK_URL = "https://dev-gateway.onzitr.com/api/customer/Product/InsertPrinterStats"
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
        conn.commit()

# --- Call once at startup, before you first access the DB ---
ensure_db_seeded()

# ------------------------------
# Scheduler (per-user, no admin)
# ------------------------------
def _this_launcher_cmd(db_path: Path, webhook_url: str, log_path: Path) -> str:
    """
    Build the launcher BAT content that calls THIS SAME file (or EXE) with --collector.
    Works both when frozen (EXE) and when running as .py (python + script).
    """
    if is_frozen():
        # Running as packaged EXE
        exe = sys.executable  # the EXE path
        call_line = f'"{exe}" --collector --db "{db_path}" --webhook "{webhook_url}" --log "{log_path}"'
    else:
        # Running as .py
        python_exe = sys.executable
        script_path = str(Path(__file__).resolve())
        call_line = f'"{python_exe}" "{script_path}" --collector --db "{db_path}" --webhook "{webhook_url}" --log "{log_path}"'

    # Use PowerShell Tee so users can tail the log
    bat = (
        "@echo off\r\n"
        f'echo [%DATE% %TIME%] Starting >> "{log_path}"\r\n'
        'powershell -NoProfile -Command "'
        f'{call_line} | Tee-Object -FilePath \'{log_path}\' -Append"\r\n'
        f'echo [%DATE% %TIME%] Completed >> "{log_path}"\r\n'
        "timeout /t 5 >NUL\r\n"
    )
    return bat

def _write_hidden_launchers(db_path: Path, webhook_url: str, log_path: Path, launcher_dir: Path):
    """
    Create a run_collector.vbs that runs the collector hidden (no console).
    Returns the full path to the .vbs file.
    """
    launcher_dir.mkdir(parents=True, exist_ok=True)
    launcher_vbs = launcher_dir / "run_collector.vbs"

    # Build the exact command that runs one collection cycle
    if is_frozen():
        exe = sys.executable  # path to your packaged EXE
        call_line = f'"{exe}" --collector --db "{db_path}" --webhook "{webhook_url}" --log "{log_path}"'
    else:
        python_exe = sys.executable
        script_path = str(Path(__file__).resolve())
        call_line = f'"{python_exe}" "{script_path}" --collector --db "{db_path}" --webhook "{webhook_url}" --log "{log_path}"'

    # VBScript that runs hidden (windowstyle 0), and **does not wait** (False)
    # IMPORTANT: double up quotes for VBScript
    vbs = f'''Set WshShell = CreateObject("WScript.Shell")
cmd = "{call_line.replace('"', '""')}"
WshShell.Run cmd, 0, False
'''
    launcher_vbs.write_text(vbs, encoding="utf-8")
    return launcher_vbs


def install_hourly_job(job_name="PrinterSNMPHourly"):
    """
    Register a 2-minute background job to run the collector hidden (no console).
    Also adds an ONLOGON trigger for per-user start. No admin required.
    """
    try:
        system = platform.system().lower()
        if "windows" in system:
            user_home    = Path.home()
            launcher_dir = Path(os.getenv("LOCALAPPDATA", str(user_home))) / "PrinterSNMP"
            log_path     = user_home / f".{job_name}.log"

            # create hidden VBS launcher (non-blocking)
            launcher_vbs = _write_hidden_launchers(DB_PATH, WEBHOOK_URL, log_path, launcher_dir)

            # Determine current user (no /IT -> no console surface)
            domain = os.environ.get("USERDOMAIN")
            uname  = os.environ.get("USERNAME", getpass.getuser())
            run_user = f"{domain}\\{uname}" if domain else uname

            # Use wscript.exe to run the VBS hidden
            tr = f'wscript.exe "{launcher_vbs}"'

            # Keep command short (TR length limit 261 chars) – this stays tiny
            subprocess.run([
                "schtasks", "/Create", "/F",
                "/TN", job_name,
                "/SC", "MINUTE", "/MO", "2",
                "/TR", tr,
                "/RU", run_user,
                "/RL", "LIMITED",
                # Do NOT use /IT – that surfaces a window
            ], check=True)

            # Fire-and-forget immediate run (hidden, no waiting)
            CREATE_NO_WINDOW = 0x08000000
            subprocess.Popen(
                ["wscript.exe", str(launcher_vbs)],
                creationflags=CREATE_NO_WINDOW
            )

            # On-logon trigger (also hidden via wscript)
            try:
                subprocess.run([
                    "schtasks", "/Create", "/F",
                    "/TN", f"{job_name}-OnLogon",
                    "/SC", "ONLOGON",
                    "/TR", tr,
                    "/RL", "LIMITED",
                ], check=True)
                print("✔ OnLogon task created.")
            except subprocess.CalledProcessError:
                # Fallback to HKCU\Run (still hidden via wscript)
                print("OnLogon task blocked by policy. Falling back to HKCU Run key…")
                run_value_name = f"{job_name}-OnLogon"
                reg_cmd = [
                    "reg", "ADD",
                    r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
                    "/V", run_value_name,
                    "/T", "REG_SZ",
                    "/D", f'wscript.exe "{launcher_vbs}"',
                    "/F"
                ]
                subprocess.run(reg_cmd, check=True)
                print(f"✔ HKCU Run key added for logon: {run_value_name}")

            print(f"✔ Scheduler installed. Log: {log_path}\n"
                  f'Tail it with PowerShell:\n  Get-Content "{log_path}" -Wait')

        else:
            # Linux/macOS cron path unchanged
            log_path = Path.home() / f".{job_name}.log"
            if is_frozen():
                exe = sys.executable
                cmd = f'"{exe}" --collector --db "{DB_PATH}" --webhook "{WEBHOOK_URL}" --log "{log_path}"'
            else:
                python_exe = sys.executable
                script_path = str(Path(__file__).resolve())
                cmd = f'"{python_exe}" "{script_path}" --collector --db "{DB_PATH}" --webhook "{WEBHOOK_URL}" --log "{log_path}"'
            cron_line = f'*/2 * * * * {cmd} # {job_name}'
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


def uninstall_hourly_job(job_name="PrinterSNMPHourly"):
    system = platform.system().lower()
    if "windows" in system:
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", job_name], check=False)
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", f"{job_name}-OnLogon"], check=False)
        # Remove HKCU Run fallback if present
        try:
            run_value_name = f"{job_name}-OnLogon"
            subprocess.run([
                "reg", "DELETE",
                r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
                "/V", run_value_name, "/F"
            ], check=False)
        except Exception:
            pass
    else:
        res = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
        existing = res.stdout if res.returncode == 0 else ""
        new_lines = [ln for ln in existing.splitlines() if job_name not in ln]
        blob = "\n".join(new_lines) + ("\n" if new_lines else "")
        subprocess.run(["crontab", "-"], input=blob, text=True)

# ------------------------------
# SNMP helpers (shared)
# ------------------------------
def strict_ipv4(ip_raw: object) -> str:
    # Normalize to text
    if isinstance(ip_raw, (bytes, bytearray)):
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

    s = unicodedata.normalize("NFKC", s).replace("\x00", "").strip()
    s = "".join(ch for ch in s if (ch.isdigit() or ch == "."))
    ipaddress.IPv4Address(s)
    return s

# Printer-MIB supplies helpers
OID_DESC_BASE  = "1.3.6.1.2.1.43.11.1.1.6.1"   # prtMarkerSuppliesDescription.1.<idx>
OID_LEVEL_BASE = "1.3.6.1.2.1.43.11.1.1.9.1"   # prtMarkerSuppliesLevel.1.<idx>

def _to_int(val, default=None):
    try:
        return int(val)
    except Exception:
        return default

def _toner_status(percent_or_none: int) -> str:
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
    if not desc:
        return None
    d = desc.lower()
    if "black" in d or d == "k" or " k " in d or d.endswith(" k") or " bk" in d:
        return "black"
    if "cyan" in d or d.endswith(" c") or " c " in d:
        return "cyan"
    if "magenta" in d or d.endswith(" m") or " m " in d:
        return "magenta"
    if "yellow" in d or d.endswith(" y") or " y " in d:
        return "yellow"
    return None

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

def probe_supplies_colors(ip: str, community: str = "public", max_idx: int = 10, timeout: int = 2):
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

        if (isinstance(desc, str) and desc.startswith("__SNMP_ERROR__")) and not _to_int(level, None):
            continue

        level_int = _to_int(level, None)
        result["raw"].append({"idx": idx, "desc": (None if isinstance(desc, str) and desc.startswith("__SNMP_ERROR__") else str(desc)), "level": level_int})

        color = _classify_color(str(desc) if desc else "")
        if color:
            result["colors"][color]["level"]  = level_int
            result["colors"][color]["status"] = _toner_status(level_int)
            result["colors"][color]["desc"]   = None if desc is None else str(desc)

    if any(result["colors"][c]["level"] is not None for c in ("cyan", "magenta", "yellow")):
        result["is_color"] = True
    else:
        result["is_color"] = False
    return result

# ------------------------------
# Collector (inlined)
# ------------------------------
def _post_with_retry(url: str, payload: dict, attempts=3, timeout=10):
    last = None
    for i in range(1, attempts+1):
        try:
            r = requests.post(url, json=payload, timeout=timeout)
            print(f"POST {url} attempt {i}/{attempts} -> {r.status_code}")
            if 200 <= r.status_code < 300:
                return True, r.text
            last = f"HTTP {r.status_code} {r.text}"
        except Exception as e:
            last = str(e)
            print("error message", last)
        time.sleep(min(2**i, 10))  # 2s,4s,8s backoff
    return False, last

def collect_once_and_push(db_path: str, webhook_url: str, community: str = "public", log_path: str | None = None):
    # 1) read printers
    with sqlite3.connect(db_path) as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, printer_name, ip_address, model, serial_number
            FROM printers
            WHERE ip_address IS NOT NULL AND TRIM(ip_address) <> ''
            ORDER BY id
        """)
        rows = cur.fetchall()
        print("printers:", rows)

    # 2) loop printers, fetch SNMP & push
    results = []
    for pid, name, ip_raw, model, serial in rows:
        try:
            ip = strict_ipv4(ip_raw)
        except Exception as e:
            results.append((pid, False, f"Bad IP: {ip_raw} -> {e}"))
            continue

        OIDS = {
            "total_pages":  "1.3.6.1.2.1.43.10.2.1.4.1.1",
            "toner_level":  "1.3.6.1.2.1.43.11.1.1.9.1.1",
            "cartridge_model": "1.3.6.1.2.1.43.11.1.1.6.1.1",
            "tray1_level":  "1.3.6.1.2.1.43.8.2.1.10.1.1",
            "tray1_maxcap": "1.3.6.1.2.1.43.8.2.1.9.1.1",
        }

        raw = {k: fetch_snmp(ip, oid, community=community, timeout=2) for k, oid in OIDS.items()}

        # color toners
        color_info = probe_supplies_colors(ip, community=community, max_idx=10, timeout=2)
        raw["is_color_printer"] = color_info["is_color"]
        raw["toners"] = color_info["colors"]

        def _to_int_safe(v, default=None):
            try: return int(v)
            except: return default

        total_pages = _to_int_safe(raw.get("total_pages"), -1)
        tray_max    = _to_int_safe(raw.get("tray1_maxcap"), 250)
        tray_lvl    = _to_int_safe(raw.get("tray1_level"), -3)
        toner       = _to_int_safe(raw.get("toner_level"), -1)
        cart        = raw.get("cartridge_model")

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
            tray_text = f"{tray_max} / {tray_max}"
        else:
            approx = int((tray_lvl/100) * tray_max)
            tray_text = f"{approx} / {tray_max}"

        payload = {
            "total_pages": total_pages,
            "toner_level": toner,
            "toner_status": toner_status,
            "cartridge_model": cart,
            "tray1_level": tray_lvl,
            "tray1_maxcap": tray_max,
            "tray_text": tray_text,
            "tray1_status": "Unknown" if tray_lvl < 0 else ("Low" if tray_lvl < 20 else "OK"),
            "tray1_approx_paper_count": int((tray_lvl / 100) * tray_max) if tray_lvl >= 0 else "Unknown",
            "tray1_max_capacity": tray_max,
            "toners": raw.get("toners", {}),
        }
        sending_json = {
            "serialNumber": serial,
            "totalPagesPrinted": total_pages,
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": raw.get("is_color_printer", False),
            "rawPayload": payload
        }
        print("sending_json:", sending_json)
        if sending_json['totalPagesPrinted'] == -1:
            return  False
        ok, msg = _post_with_retry(webhook_url, sending_json)
        results.append((pid, ok, msg if ok else f"POST failed: {msg}"))

    return results

# ------------------------------
# Worker/GUI bits
# ------------------------------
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
            data[k] = fetch_snmp(self.ip, oid, self.community, timeout=2)

        color_info = probe_supplies_colors(self.ip, self.community, max_idx=10, timeout=2)
        data["is_color_printer"] = color_info["is_color"]
        data["toners"] = color_info["colors"]
        data["supplies_raw"] = color_info["raw"]
        print("data", data)
        self.finished.emit(data)

class LiveStatusDialog(QDialog):
    def __init__(self, ip, serial_number, community='public', parent=None):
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
        total_pages = self._to_int(d.get("total_pages"), -1)
        toner = self._to_int(d.get("toner_level"), -1)
        cart = d.get("cartridge_model")
        tray_max = self._to_int(d.get("tray1_maxcap"), 250)
        tray_lvl = self._to_int(d.get("tray1_level"), -3)

        if toner < 0: toner_status = "Unknown"
        elif toner == 0: toner_status = "Empty"
        elif toner < 20: toner_status = "Low"
        elif toner < 60: toner_status = "Medium"
        else: toner_status = "Full"

        if tray_lvl < 0:
            tray_text = f"Unknown / {tray_max}"
        elif tray_lvl == 0:
            tray_text = f"{tray_max} / {tray_max}"
        else:
            approx = int((tray_lvl/100) * tray_max)
            tray_text = f"{approx} / {tray_max}"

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
            "toners": d.get("toners", {}),
        }
        sending_json = {
            "serialNumber": self.serial_number,
            "totalPagesPrinted": total_pages,
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": d.get("is_color_printer", False),
            "rawPayload": payload
        }
        if sending_json['totalPagesPrinted'] == -1:
            return False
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

# ---- NEW: SchedulerWorker to avoid blocking UI on login ----
class SchedulerWorker(QThread):
    ok = pyqtSignal()
    err = pyqtSignal(str)
    def run(self):
        try:
            install_hourly_job()
            self.ok.emit()
        except Exception as e:
            self.err.emit(str(e))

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
        self.table.setRowCount(0)
        try:
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("SELECT id,printer_name, ip_address,model,serial_number FROM printers ORDER BY id")
                rows = cur.fetchall()

            for r, (pid,name, ip_address, model, serial_number) in enumerate(rows):
                self.table.insertRow(r)
                self.table.setItem(r, 0, QTableWidgetItem(str(pid)))
                self.table.setItem(r, 1, QTableWidgetItem(str(name)))
                self.table.setItem(r, 2, QTableWidgetItem(ip_address))
                self.table.setItem(r, 3, QTableWidgetItem(model if model else ""))
                self.table.setItem(r, 4, QTableWidgetItem(serial_number))
                self._add_action_buttons(row=r, printer_id=pid)

        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error",
                                f"Could not load printers.\n{e}\n\n"
                                "Make sure the 'printers' table exists and columns (id, name, status) are correct.")

    def _add_action_buttons(self, row: int, printer_id: int):
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        btn_view = QPushButton("View")
        btn_status = QPushButton("Status")
        btn_edit = QPushButton("Edit")
        btn_del  = QPushButton("Delete")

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
                cur.execute("SELECT ip_address,serial_number FROM printers WHERE id = ?", (printer_id,))
                row = cur.fetchone()
            if not row:
                QMessageBox.information(self, "Not found", "Printer no longer exists.")
                self.load_printers()
                return

            ip = strict_ipv4(row[0])
            serial_number = row[1]
            dlg = LiveStatusDialog(ip, serial_number, community="public", parent=self)
            dlg.resize(420, 260)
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

        pid, name, ip_address, model, serial_number = printer
        dlg = EditPrinterDialog(name or "", ip_address or "", model or "", serial_number or "", parent=self)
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
            self.load_printers()
        except sqlite3.OperationalError as e:
            QMessageBox.warning(self, "Database Error", str(e))

class EditPrinterDialog(QDialog):
    # FIXED order: name, ip, model, serial
    def __init__(self, name: str, ipaddr: str, model: str, serial: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Printer")
        layout = QFormLayout(self)

        self.name_edit   = QLineEdit(name)
        self.ip_edit     = QLineEdit(ipaddr)
        self.model_edit  = QLineEdit(model)
        self.serial_edit = QLineEdit(serial)

        layout.addRow("Name:", self.name_edit)
        layout.addRow("IP Address:", self.ip_edit)
        layout.addRow("Model:", self.model_edit)
        layout.addRow("Serial Number:", self.serial_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self):
        return (
            self.name_edit.text().strip(),
            self.ip_edit.text().strip(),
            self.model_edit.text().strip(),
            self.serial_edit.text().strip(),
        )

# ---------- Auth (Register/Login Tabs) ----------
class AuthApp(QWidget):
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

        self.auth_page = AuthApp()
        self.printers_page = self._wrap_printers_page_with_header()

        self.stack.addWidget(self.auth_page)       # index 0
        self.stack.addWidget(self.printers_page)   # index 1

        self.auth_page.logged_in.connect(self.on_logged_in)

        if self.is_logged_in():
            username = self.get_saved_username()
            self.welcome_label.setText(f"Welcome, {username}")
            self.printers.load_printers()
            self.stack.setCurrentIndex(1)
        else:
            self.stack.setCurrentIndex(0)

        self._sched_worker = None

    def _wrap_printers_page_with_header(self):
        container = QWidget()
        vbox = QVBoxLayout(container)

        header = QHBoxLayout()
        self.welcome_label = QLabel("Welcome")
        logout_btn = QPushButton("Logout")
        logout_btn.clicked.connect(self.logout)
        header.addWidget(self.welcome_label)
        header.addStretch(1)
        header.addWidget(logout_btn)

        self.printers = PrintersPage()

        vbox.addLayout(header)
        vbox.addWidget(self.printers)
        container.setLayout(vbox)
        return container

    def on_logged_in(self, username: str):
        self.welcome_label.setText(f"Welcome, {username}")
        self.printers.load_printers()
        self.save_session(username)

        # kick scheduler in background (non-blocking)
        self._sched_worker = SchedulerWorker()
        self._sched_worker.ok.connect(lambda: print("Scheduler installed"))
        self._sched_worker.err.connect(
            lambda msg: QMessageBox.warning(self, "Background Scheduler", f"Could not install hourly task:\n{msg}")
        )
        self._sched_worker.start()

        self.stack.setCurrentIndex(1)

    def logout(self):
        self.auth_page.login_username.clear()
        self.auth_page.login_password.clear()
        try:
            uninstall_hourly_job()
        except Exception:
            pass
        self.clear_session()
        self.stack.setCurrentIndex(0)

    # Session Handling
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

# ---------- CLI & app entry ----------
def run_collector_cli(db: str, webhook: str, community: str, log: str | None):
    res = collect_once_and_push(db, webhook, community, log)
    # Optional: print results if you want
    # for pid, ok, msg in res:
    #     print(f"[{pid}] {'OK' if ok else 'FAIL'} - {msg}")

def main():
    parser = argparse.ArgumentParser(description="Printer Manager (GUI + collector)")
    parser.add_argument("--collector", action="store_true", help="Run one collection cycle and exit")
    parser.add_argument("--db", default=str(DB_PATH), help="Path to SQLite DB")
    parser.add_argument("--webhook", default=WEBHOOK_URL, help="Webhook URL")
    parser.add_argument("--community", default="public", help="SNMP community (v1)")
    parser.add_argument("--log", help="Path to append logs", default=None)
    args = parser.parse_args()

    if args.collector:
        run_collector_cli(args.db, args.webhook, args.community, args.log)
        return

    # GUI
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()
# nn