import sys
import sqlite3
import bcrypt
from functools import partial
from PyQt5.QtCore import pyqtSignal, QThread
from PyQt5.QtWidgets import (
    QApplication, QWidget, QMainWindow, QVBoxLayout, QFormLayout, QTabWidget,
    QLineEdit, QPushButton, QMessageBox, QLabel, QTableWidget, QTableWidgetItem,
    QHBoxLayout, QStackedWidget, QDialog, QDialogButtonBox
)
from pathlib import Path
import platform, subprocess, os
import asyncio
import warnings
import getpass
import argparse, time, json, requests
from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
    ObjectType, ObjectIdentity, get_cmd,next_cmd
)


import ipaddress, unicodedata, re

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
# WEBHOOK_URL = "https://dev-gateway.onzitr.com/api/customer/Product/InsertPrinterStats"
# WEBHOOK_URL = "https://stage-gateway.onzitr.com/api/customer/Product/InsertPrinterStats"
WEBHOOK_URL = "https://gateway.onzitr.com/api/customer/Product/InsertPrinterStats"
APP_NAME = "PrinterManager"

# ################################ fetching a3 and a4 counters ################################

# Canon enterprise sheet counters (match your iR2006N dump)
CANON_TOTAL_SHEETS_OID   = "1.3.6.1.4.1.1602.1.11.2.1.1.3.1"  # "Total 1"
CANON_A3_SHEETS_OID      = "1.3.6.1.4.1.1602.1.11.2.1.1.3.2"  # "Total (Black/Large)" ~ A3
CANON_A4_SHEETS_OID      = "1.3.6.1.4.1.1602.1.11.2.1.1.3.3"  # "Total (Black/Small)" ~ A4/A4R

# Ricoh engine counters (vendor total by function; per-size varies by family)
RICOH_ENG_TOTAL_OID    = "1.3.6.1.4.1.367.3.2.1.2.19.1.0"    # total impressions (vendor)
RICOH_PRINT_TOTAL_OID  = "1.3.6.1.4.1.367.3.2.1.2.19.2.0"    # optional
RICOH_COPY_TOTAL_OID   = "1.3.6.1.4.1.367.3.2.1.2.19.4.0"    # optional

# Xerox: reliable cross-family is the standard Printer-MIB counter
PRINTER_MIB_TOTAL_OID  = "1.3.6.1.2.1.43.10.2.1.4.1.1"       # prtMarkerLifeCount.1.1


# System OIDs for detection
SYS_DESCR_OID          = "1.3.6.1.2.1.1.1.0"
SYS_OBJECTID_OID       = "1.3.6.1.2.1.1.2.0"


def as_int(value):
    """Robustly coerce common SNMP python/str types to int; None on failure."""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    s = str(value).strip()
    for p in ("Counter32:", "Gauge32:", "INTEGER:", "Counter64:"):
        if s.startswith(p):
            s = s.split(":", 1)[1].strip()
            break
    try:
        return int(s)
    except Exception:
        return None
    
def detect_vendor(sysdescr: str, sysobjectid: str) -> str:
    s = (sysdescr or "").lower()
    oid = str(sysobjectid or "")
    # Check enterprise roots if present in sysObjectID
    if ".1.3.6.1.4.1.1602" in oid or "canon" in s:
        return "Canon"
    if ".1.3.6.1.4.1.367" in oid or "ricoh" in s or "lanier" in s or "savin" in s:
        return "Ricoh"
    if ".1.3.6.1.4.1.253" in oid or "xerox" in s or "fuji xerox" in s:
        return "Xerox"
    if ".1.3.6.1.4.1.1347" in oid or "konica" in s or "minolta" in s or "bizhub" in s:
        return "Konica Minolta"
    # Fallback: try brand keywords
    if "canon" in s:  return "Canon"
    if "ricoh" in s or "lanier" in s or "savin" in s: return "Ricoh"
    if "xerox" in s:  return "Xerox"
    if "konica" in s or "minolta" in s or "bizhub" in s: return "Konica Minolta"
    return "Unknown"

# def try_fetch_int(ip: str, oid: str, community: str, timeout: int = 2) -> Optional[int]:
#     """Use your existing fetch_snmp() and coerce to int if present."""
#     v = fetch_snmp(ip, oid, community, timeout=timeout)
#     try:
#         return int(v)
#     except Exception:
#         return None
    

# ---------- Vendor probes (return dict with consistent keys) -------------------

def probe_canon(ip, community, timeout=2):
    total = as_int(fetch_snmp(ip, CANON_TOTAL_SHEETS_OID, community, timeout=timeout))
    a3    = as_int(fetch_snmp(ip, CANON_A3_SHEETS_OID,    community, timeout=timeout))
    a4    = as_int(fetch_snmp(ip, CANON_A4_SHEETS_OID,    community, timeout=timeout))
    eng   = as_int(fetch_snmp(ip, PRINTER_MIB_TOTAL_OID,  community, timeout=timeout))
    return {
        "vendor": "Canon",
        "total_pages": total if total is not None else eng,
        "a3_pages": a3,
        "a4_pages": a4,
        "engine_total_impressions": eng,
        "counter_source": "canon_sheets" if total is not None else "printer_mib_engine",
        "debug_counter_oids": {
            "canon_total_sheets": CANON_TOTAL_SHEETS_OID,
            "canon_a3_sheets": CANON_A3_SHEETS_OID,
            "canon_a4_sheets": CANON_A4_SHEETS_OID,
            "printer_mib_engine_total": PRINTER_MIB_TOTAL_OID,
        },
    }

def probe_ricoh(ip, community, timeout=2):
    # Vendor total (best) with fall back to standard Printer-MIB.
    r_total = as_int(fetch_snmp(ip, RICOH_ENG_TOTAL_OID,   community, timeout=timeout))
    p_total = as_int(fetch_snmp(ip, PRINTER_MIB_TOTAL_OID, community, timeout=timeout))
    return {
        "vendor": "Ricoh",
        "total_pages": r_total if r_total is not None else p_total,
        "a3_pages": None,   # most Ricoh models don't expose lifetime A3/A4 over SNMP
        "a4_pages": None,
        "engine_total_impressions": r_total if r_total is not None else p_total,
        "counter_source": "ricoh_engine" if r_total is not None else "printer_mib_engine",
        "debug_counter_oids": {
            "ricoh_eng_total": RICOH_ENG_TOTAL_OID,
            "printer_mib_engine_total": PRINTER_MIB_TOTAL_OID,
        },
    }

def probe_xerox(ip, community, timeout=2):
    # Reliable cross-family: Printer-MIB engine total
    eng = as_int(fetch_snmp(ip, PRINTER_MIB_TOTAL_OID, community, timeout=timeout))
    return {
        "vendor": "Xerox",
        "total_pages": eng,
        "a3_pages": None,  # lifetime A3/A4 generally not exposed over SNMP
        "a4_pages": None,
        "engine_total_impressions": eng,
        "counter_source": "printer_mib_engine",
        "debug_counter_oids": {
            "printer_mib_engine_total": PRINTER_MIB_TOTAL_OID,
        },
    }

def probe_konica_minolta(ip, community, timeout=2):
    # Cross-family fallback to standard total; KM per-size is model-specific
    eng = as_int(fetch_snmp(ip, PRINTER_MIB_TOTAL_OID, community, timeout=timeout))
    return {
        "vendor": "Konica Minolta",
        "total_pages": eng,
        "a3_pages": None,  # often not available generically
        "a4_pages": None,
        "engine_total_impressions": eng,
        "counter_source": "printer_mib_engine",
        "debug_counter_oids": {
            "printer_mib_engine_total": PRINTER_MIB_TOTAL_OID,
        },
    }


# ################################ fetching a3 and a4 counters ends here ################################

################################## fetching errors starts here ##########################################

# --- Printer-MIB enums we care about ---


PRT_ALERT = "1.3.6.1.2.1.43.18.1.1"
ALERT_INSTANCE_CANDIDATES = [f"1.{i}" for i in range(1, 6)]
PRT_ALERT_SEVERITY = {1:"other", 2:"unknown", 3:"warning", 4:"critical"}
PRT_ALERT_BASE = "1.3.6.1.2.1.43.18.1.1"

PRT_ALERT_COLS = {
    "severity":   PRT_ALERT_BASE + ".2",
    "training":   PRT_ALERT_BASE + ".3",
    "group":      PRT_ALERT_BASE + ".4",
    "groupIndex": PRT_ALERT_BASE + ".5",
    "location":   PRT_ALERT_BASE + ".6",
    "code":       PRT_ALERT_BASE + ".7",
    "description":PRT_ALERT_BASE + ".8",
    "time":       PRT_ALERT_BASE + ".9",
}


PRT_ALERT_GROUP = {
    3:"input", 4:"output", 5:"marker", 6:"markerSupplies",
    7:"markerColorant", 8:"mediaPath", 9:"channel",
    10:"interpreter", 11:"marker-supply",
}
# Some pragmatic code hints (vendor-agnostic-ish).
# You can extend this table as you observe more codes on your fleet.
VENDORISH_ALERT_CODE_HINTS = {
    1100:"Toner/Cartridge low",
    1101:"Toner/Cartridge end of life",
    1102:"Toner/Cartridge missing or not recognized",
    1200:"Drum/Photoconductor near end",
    1201:"Drum/Photoconductor end of life",
    3001:"Paper jam", 3002:"Door/Cover open", 3003:"No paper / tray empty",
}

HR_ERR_BITS_CLONE = [
    "lowPaper",                 # bit 0
    "noPaper",                  # bit 1
    "lowToner",                 # bit 2
    "noToner",                  # bit 3
    "doorOpen",                 # bit 4
    "jammed",                   # bit 5
    "offline",                  # bit 6
    "serviceRequested",         # bit 7
    "inputTrayMissing",         # bit 8
    "outputTrayMissing",        # bit 9
    "markerSupplyMissing",      # bit 10
    "outputNearFull",           # bit 11
    "outputFull",               # bit 12
    "inputTrayEmpty",           # bit 13
    "overduePreventiveMaintenance" # bit 14
    # (spec allows more bits; extend if needed)
]

def _to_bytes_from_snmp(val) -> bytes:
    """Best-effort to get raw bytes from whatever fetch_snmp returns."""
    if val is None:
        return b""
    if isinstance(val, (bytes, bytearray)):
        return bytes(val)
    s = str(val).strip()
    if s == "" or s == '" "' or s == " ":
        return b""
    # net-snmp sometimes shows Hex-STRING like "0x00" or "00"
    try:
        if s.startswith("0x"):
            return bytes.fromhex(s[2:])
        # Hex-STRING printed as spaced hex: "00 FF 01"
        if all(c in "0123456789ABCDEFabcdef " for c in s) and len(s.replace(" ", "")) % 2 == 0:
            return bytes.fromhex(s.replace(" ", ""))
    except Exception:
        pass
    # fall back: treat as latin-1 bytes
    try:
        return s.encode("latin1", errors="ignore")
    except Exception:
        return b""
    
def parse_hr_printer_error_bits(val) -> list[str]:
    data = _to_bytes_from_snmp(val)
    flags: list[str] = []
    # The MIB defines up to (at least) 2 octets; scan what we got
    for byte_index, b in enumerate(data[:2]):
        for bit in range(8):
            if b & (1 << bit):
                idx = byte_index * 8 + bit
                if idx < len(HR_ERR_BITS_CLONE):
                    flags.append(HR_ERR_BITS_CLONE[idx])
                else:
                    flags.append(f"bit{idx}")
    return flags


def _as_int_safe(v):
    try: return int(str(v))
    except: return None

def _alert_instance_oids(suffix):
    # suffix like "1.1"
    return {
        "severity":   f"{PRT_ALERT}.2.{suffix}",
        "training":   f"{PRT_ALERT}.3.{suffix}",
        "group":      f"{PRT_ALERT}.4.{suffix}",
        "groupIndex": f"{PRT_ALERT}.5.{suffix}",
        "location":   f"{PRT_ALERT}.6.{suffix}",
        "code":       f"{PRT_ALERT}.7.{suffix}",
        "description":f"{PRT_ALERT}.8.{suffix}",
        "time":       f"{PRT_ALERT}.9.{suffix}",
    }


def fetch_prt_alerts_direct(ip, community, timeout=2, max_rows=10):
    """Use GET on known instance OIDs (no walk). Returns list of rows."""
    rows = []
    for suf in ALERT_INSTANCE_CANDIDATES:
        oids = _alert_instance_oids(suf)
        # If there's no row here, code/severity/group will come back None or an error string.
        sev = fetch_snmp(ip, oids["severity"], community, timeout=timeout)
        grp = fetch_snmp(ip, oids["group"], community, timeout=timeout)
        code = fetch_snmp(ip, oids["code"], community, timeout=timeout)

        sev_i = _as_int_safe(sev)
        grp_i = _as_int_safe(grp)
        code_i = _as_int_safe(code)

        # Accept a row if we have at least severity+group+code as integers
        if sev_i is None and grp_i is None and code_i is None:
            continue

        desc = fetch_snmp(ip, oids["description"], community, timeout=timeout)
        loc  = _as_int_safe(fetch_snmp(ip, oids["location"], community, timeout=timeout))
        trg  = _as_int_safe(fetch_snmp(ip, oids["training"], community, timeout=timeout))
        gidx = _as_int_safe(fetch_snmp(ip, oids["groupIndex"], community, timeout=timeout))
        tm   = fetch_snmp(ip, oids["time"], community, timeout=timeout)

        rows.append({
            "_k": suf,
            "severity": sev_i, "training": trg, "group": grp_i, "groupIndex": gidx,
            "location": loc, "code": code_i,
            "description": (str(desc).strip().strip('"') if desc is not None else ""),
            "time": str(tm) if tm is not None else "",
        })
        if len(rows) >= max_rows:
            break
    return rows

def _walk_column(ip, community, col_oid, timeout=2, max_rows=50):
    try:
        from pysnmp.hlapi import (
            SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
            ObjectType, ObjectIdentity, nextCmd
        )
    except Exception:
        return {}

    out = {}
    for (errInd, errStat, errIdx, varBinds) in nextCmd(
        SnmpEngine(),
        CommunityData(community, mpModel=0),  # SNMPv1 (matches your CLI)
        UdpTransportTarget((ip, 161), timeout=timeout, retries=1),
        ContextData(),
        ObjectType(ObjectIdentity(col_oid)),
        lexicographicMode=False
    ):
        if errInd or errStat:
            break
        for oid, val in varBinds:
            s = str(oid)
            if not s.startswith(col_oid + "."):
                return out
            row_key = s[len(col_oid) + 1:]  # keep suffix like "1.1"
            out[row_key] = val
            if len(out) >= max_rows:
                return out
    return out



def walk_prt_alert_table(ip, community, timeout=2, max_rows=50):
    col_maps = {name: _walk_column(ip, community, oid, timeout, max_rows)
                for name, oid in PRT_ALERT_COLS.items()}
    all_keys = set().union(*[set(m.keys()) for m in col_maps.values()]) if col_maps else set()
    rows = []
    for k in sorted(all_keys):
        row = {"_k": k}
        for name, m in col_maps.items():
            v = m.get(k)
            if v is None:
                continue
            if name in ("severity","training","group","groupIndex","location","code"):
                try: row[name] = int(str(v))
                except: row[name] = str(v)
            elif name == "description":
                row[name] = str(v).strip().strip('"')
            else:
                row[name] = str(v)
        rows.append(row)
    return rows

def enrich_alert_row_with_text(row, toner_level_pct=None, colorant="black"):
    sev_text = PRT_ALERT_SEVERITY.get(row.get("severity"), str(row.get("severity") or ""))
    group_text = PRT_ALERT_GROUP.get(row.get("group"), f"group-{row.get('group')}")
    desc = (row.get("description") or "").strip()
    code = row.get("code")
    hint = VENDORISH_ALERT_CODE_HINTS.get(code)

    parts = []
    if sev_text: parts.append(sev_text.capitalize())
    parts.append(group_text.replace("-", " "))
    if hint: parts.append(hint)
    elif desc: parts.append(desc)
    else: parts.append(f"Alert code {code}")

    if row.get("group") in (6, 11):  # supplies
        if colorant: parts.append(f"({colorant})")
        if toner_level_pct is not None: parts.append(f"[level: {toner_level_pct}%]")
    return " - ".join([p for p in parts if p])


def fetch_error_logs_generic_clone(ip, community, max_rows=50, timeout=2):
    # Optional: color/level for nicer messages
    color = fetch_snmp(ip, "1.3.6.1.2.1.43.12.1.1.4.1.1", community, timeout=timeout)
    color = str(color) if color else "black"
    lvl = fetch_snmp(ip, "1.3.6.1.2.1.43.11.1.1.9.1.1", community, timeout=timeout)
    try:
        lvl = int(lvl) if lvl not in (None, "") else None
        if lvl is not None: lvl = max(0, min(100, lvl))
    except: lvl = None

    rows = fetch_prt_alerts_direct(ip, community, timeout=timeout, max_rows=max_rows)
    msgs = [enrich_alert_row_with_text(r, toner_level_pct=lvl, colorant=color) for r in rows if r.get("code") is not None]
    print("msgs",msgs)
    if not msgs:
        # Fallback generic bit flags
        # bits = str(fetch_snmp(ip, "1.3.6.1.2.1.25.3.5.1.2.1", community, timeout=timeout) or "").strip().strip('"')
        # if bits and bits != " ":
        #     msgs.append("Generic printer error state present")
        raw = fetch_snmp(ip, "1.3.6.1.2.1.25.3.5.1.2.1", community, timeout=timeout)  # hrPrinterDetectedErrorState
        flags = parse_hr_printer_error_bits(raw)
        try:
            status_val = fetch_snmp(ip, "1.3.6.1.2.1.25.3.5.1.1.1", community, timeout=timeout)  # hrPrinterStatus
            status_map = {1:"other", 2:"unknown", 3:"idle", 4:"printing", 5:"warmup"}
            status_txt = status_map.get(int(str(status_val)), str(status_val))
        except Exception:
            status_txt = None

        if flags:
            # If you want to be conservative, ignore lone 'offline' if device still answers SNMP, etc.
            msgs.append(" / ".join(flags))
    return msgs


################################## fetching errors ends here ##########################################


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)

def app_data_dir() -> Path:
    base = Path(os.getenv("LOCALAPPDATA", Path.home()))
    p = base / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p

def resource_path(rel: str) -> Path:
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
    seed = resource_path("printer_data.db")
    if seed.exists():
        DB_PATH.write_bytes(seed.read_bytes())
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
        conn.commit()

ensure_db_seeded()

# ------------------------------
# Scheduler (per-user, no admin)
# ------------------------------

def _write_hidden_launchers(db_path: Path, webhook_url: str, log_path: Path, launcher_dir: Path):
    launcher_dir.mkdir(parents=True, exist_ok=True)
    launcher_vbs = launcher_dir / "run_collector.vbs"

    if is_frozen():
        exe = sys.executable
        call_line = f'"{exe}" --collector --db "{db_path}" --webhook "{webhook_url}" --log "{log_path}"'
    else:
        python_exe = sys.executable
        script_path = str(Path(__file__).resolve())
        call_line = f'"{python_exe}" "{script_path}" --collector --db "{db_path}" --webhook "{webhook_url}" --log "{log_path}"'

    # Do NOT wait (False) to avoid blocking UI
    vbs = f'''Set WshShell = CreateObject("WScript.Shell")
cmd = "{call_line.replace('"', '""')}"
WshShell.Run cmd, 0, False
'''
    launcher_vbs.write_text(vbs, encoding="utf-8")
    return launcher_vbs

def install_hourly_job(job_name="PrinterSNMPHourly"):
    try:
        system = platform.system().lower()
        if "windows" in system:
            user_home    = Path.home()
            launcher_dir = Path(os.getenv("LOCALAPPDATA", str(user_home))) / "PrinterSNMP"
            log_path     = user_home / f".{job_name}.log"

            launcher_vbs = _write_hidden_launchers(DB_PATH, WEBHOOK_URL, log_path, launcher_dir)

            domain = os.environ.get("USERDOMAIN")
            uname  = os.environ.get("USERNAME", getpass.getuser())
            run_user = f"{domain}\\{uname}" if domain else uname

            tr = f'wscript.exe "{launcher_vbs}"'

            subprocess.run([
                "schtasks", "/Create", "/F",
                "/TN", job_name,
                "/SC", "MINUTE", "/MO", "10",
                "/TR", tr,
                "/RU", run_user,
                "/RL", "LIMITED",
            ], check=True)

            # Fire-and-forget immediate run
            CREATE_NO_WINDOW = 0x08000000
            subprocess.Popen(["wscript.exe", str(launcher_vbs)], creationflags=CREATE_NO_WINDOW)

            try:
                subprocess.run([
                    "schtasks", "/Create", "/F",
                    "/TN", f"{job_name}-OnLogon",
                    "/SC", "ONLOGON",
                    "/TR", tr,
                    "/RL", "LIMITED",
                ], check=True)
            except subprocess.CalledProcessError:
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

            print(f"✔ Scheduler installed. Log: {log_path}\n"
                  f'Tail it with PowerShell:\n  Get-Content "{log_path}" -Wait')

        else:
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
    if isinstance(ip_raw, (bytes, bytearray)):
        for enc in ("utf-8", "utf-16-le", "latin-1"):
            try:
                s = ip_raw.decode(enc); break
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
        result["raw"].append({
            "idx": idx,
            "desc": (None if isinstance(desc, str) and desc.startswith("__SNMP_ERROR__") else str(desc)),
            "level": level_int
        })

        color = _classify_color(str(desc) if desc else "")
        if color:
            result["colors"][color]["level"]  = level_int
            result["colors"][color]["status"] = _toner_status(level_int)
            result["colors"][color]["desc"]   = None if desc is None else str(desc)

    result["is_color"] = any(result["colors"][c]["level"] is not None for c in ("cyan", "magenta", "yellow"))
    return result

# ------------------------------
# ERROR LOGS: return ONLY real errors as a list of strings.
# If no errors found -> return empty list (caller will send a text instead).
# ------------------------------

_HR_ERR_BITS = {
    0:"Low paper", 1:"No paper", 2:"Low toner", 3:"No toner", 4:"Door open",
    5:"Paper jam", 6:"Offline", 7:"Service requested", 8:"Input tray missing",
    9:"Output tray missing", 10:"Marker supply missing", 11:"Output near full",
    12:"Output full", 13:"Input tray empty", 14:"Overdue preventive maintenance"
}


def _octetstring_to_bytes(s: str) -> bytes:
    if s is None:
        return b""
    s = s.strip()
    if s.startswith("0x"):
        try: return bytes.fromhex(s[2:].replace(" ", ""))
        except Exception: pass
    m = re.findall(r"\\x([0-9A-Fa-f]{2})", s)
    if m:
        return bytes(int(h,16) for h in m)
    try:
        if re.fullmatch(r"[0-9A-Fa-f ]{2,}", s):
            return bytes.fromhex(s.replace(" ", ""))
    except Exception:
        pass
    try: return s.encode("latin-1", "ignore")
    except Exception: return b""

def _decode_hr_error_bits_to_messages(s: str) -> list[str]:
    data = _octetstring_to_bytes(s)
    messages = []
    for i, byte in enumerate(data):
        for b in range(8):
            bit_index = i*8 + b
            if bit_index not in _HR_ERR_BITS:
                continue
            if byte & (1 << (7 - b)):
                messages.append(_HR_ERR_BITS[bit_index])
    return messages

# Simple SNMP GET wrapper to string

def _snmp_get_str(ip: str, oid: str, community: str = "public", timeout: int = 2) -> str:
    v = fetch_snmp(ip, oid, community, timeout=timeout)
    return v if isinstance(v, str) else str(v)

# HR indices (no walk)

def fetch_hr_printer_indices(ip: str, community: str = "public",
                             max_index: int = 64, consecutive_misses: int = 8, timeout: int = 2):
    HR_DEVICE_TYPE_BASE   = "1.3.6.1.2.1.25.3.2.1.2"   # hrDeviceType.<idx>
    HR_DEVICE_PRINTER_OID = "1.3.6.1.2.1.25.3.1.5"     # printer
    out, misses = [], 0
    for idx in range(1, max_index + 1):
        s = _snmp_get_str(ip, f"{HR_DEVICE_TYPE_BASE}.{idx}", community, timeout)
        if not s or s.lower().startswith(("__snmp_error__", "nosuch")):
            misses += 1
            if misses >= consecutive_misses:
                break
            continue
        misses = 0
        if HR_DEVICE_PRINTER_OID in s:
            out.append(idx)
    return out

# Tray & cover issues (no walk)

def fetch_cover_tray_issues(ip: str, community: str = "public", timeout: int = 2) -> list[str]:
    issues: list[str] = []

    # Covers
    COV_BASE = "1.3.6.1.2.1.43.6.1.1.3"
    for idx in range(1, 6):
        raw = _snmp_get_str(ip, f"{COV_BASE}.{idx}", community, timeout)
        if not raw or raw.lower().startswith(("__snmp_error__", "nosuch")):
            continue
        try: code = int(raw)
        except: code = None
        if code in (3, 5):  # doorOpen or interlockOpen
            issues.append(f"Cover {idx}: Door open")

    # Tray 1 level (%). 0 -> empty, <20 -> low
    TRAY1_LVL = "1.3.6.1.2.1.43.8.2.1.10.1.1"
    lvl_raw = _snmp_get_str(ip, TRAY1_LVL, community, timeout)
    try:
        lvl = int(lvl_raw)
        if lvl == 0:
            issues.append("Tray 1: Empty")
        elif 0 < lvl < 20:
            issues.append(f"Tray 1: Low (~{lvl}%)")
    except Exception:
        pass

    return issues

# Console display buffer (treat each non-empty line as a potential issue string)

def fetch_console_messages(ip: str, community: str = "public", max_lines: int = 64,
                           consecutive_misses: int = 8, timeout: int = 2) -> list[str]:
    BASE = "1.3.6.1.2.1.43.16.5.1.2.1"
    out: list[str] = []
    misses = 0
    for idx in range(1, max_lines + 1):
        s = _snmp_get_str(ip, f"{BASE}.{idx}", community, timeout)
        if not s or s.lower().startswith(("__snmp_error__", "nosuch")) or not s.strip():
            misses += 1
            if misses >= consecutive_misses:
                break
            continue
        out.append(s.strip())
        misses = 0
    return out

# Aggregator: return list[str] of errors; empty list if none

def fetch_error_logs_generic(ip: str, community: str = "public", max_rows: int = 200) -> list[str]:
    messages: list[str] = []

    # A) HR error bits -> human messages (no row if none)
    ERR_OID_BASE = "1.3.6.1.2.1.25.3.5.1.2"
    indices = fetch_hr_printer_indices(ip, community) or [1]
    for idx in indices:
        raw = _snmp_get_str(ip, f"{ERR_OID_BASE}.{idx}", community)
        if raw and not raw.lower().startswith(("__snmp_error__", "nosuch")):
            msgs = _decode_hr_error_bits_to_messages(raw)
            messages.extend(msgs)

    # B) Cover/Tray synthetic issues
    messages.extend(fetch_cover_tray_issues(ip, community))

    # C) Console lines (if exposed) – add but dedupe
    console = fetch_console_messages(ip, community)
    for line in console:
        if line not in messages:
            messages.append(line)

    # Deduplicate while preserving order
    seen = set()
    unique_msgs = []
    for m in messages:
        if m not in seen:
            seen.add(m)
            unique_msgs.append(m)

    return unique_msgs[:max_rows]

# ------------------------------
# Collector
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
        time.sleep(min(2**i, 10))
    return False, last

def collect_once_and_push(db_path: str, webhook_url: str, community: str = "public", log_path: str | None = None):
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
            "sysDescr":    SYS_DESCR_OID,
            "sysObjectID": SYS_OBJECTID_OID,
        }

        raw = {k: fetch_snmp(ip, oid, community=community, timeout=2) for k, oid in OIDS.items()}
        
        
        vendor = detect_vendor(raw.get("sysDescr"), raw.get("sysObjectID"))
        print("detected vendor:", vendor)
        # Vendor-specific counters with Canon-style keys
        if vendor == "Canon":
            counters = probe_canon(ip, community, timeout=2)
        elif vendor == "Ricoh":
            counters = probe_ricoh(ip, community, timeout=2)
        elif vendor == "Xerox":
            counters = probe_xerox(ip, community, timeout=2)
        elif vendor == "Konica Minolta":
            counters = probe_konica_minolta(ip, community, timeout=2)
        else:
            # Unknown vendor: fallback to standard
            eng = as_int(raw.get("engine_total_impressions"))
            counters = {
                "vendor": vendor,
                "total_pages": eng,
                "a3_pages": None,
                "a4_pages": None,
                "engine_total_impressions": eng,
                "counter_source": "printer_mib_engine",
                "debug_counter_oids": {
                    "printer_mib_engine_total": PRINTER_MIB_TOTAL_OID,
                },
            }

        # Merge counters into payload (keeping your existing fields)
        raw.update(counters)

        

        # color toners
        color_info = probe_supplies_colors(ip, community=community, max_idx=10, timeout=2)
        raw["is_color_printer"] = color_info["is_color"]
        raw["toners"] = color_info["colors"]

        # ERROR messages (strings only). If empty -> we'll send text "No errors found" instead of a list.
        error_messages = fetch_error_logs_generic_clone(ip, community=community, max_rows=50)

        def _to_int_safe(v, default=None):
            try: return int(v)
            except: return default

        total_pages = _to_int_safe(raw.get("total_pages"), -1)
        tray_max    = _to_int_safe(raw.get("tray1_maxcap"), 250)
        tray_lvl    = _to_int_safe(raw.get("tray1_level"), -3)
        toner       = _to_int_safe(raw.get("toner_level"), -1)
        a3_pages       = _to_int_safe(raw.get("a3_pages"), 0)
        a4_pages       = _to_int_safe(raw.get("a4_pages"), 0)
        cart        = raw.get("cartridge_model")
        

        if toner < 0: toner_status = "Unknown"
        elif toner == 0: toner_status = "Empty"
        elif toner < 20: toner_status = "Low"
        elif toner < 60: toner_status = "Medium"
        else: toner_status = "Full"

        if tray_lvl < 0:
            tray_text = f"Unknown / {tray_max}"
        elif tray_lvl == 0:
            tray_text = f"Empty / {tray_max}"
            # tray_text = f"{tray_max} / {tray_max}"
        else:
            approx = int((tray_lvl/100) * tray_max)
            tray_text = f"{approx} / {tray_max}"

        payload = {
            "totalpages": total_pages,
            "a3pages": a3_pages,
            "a4pages": a4_pages,
            "tonerlevel": toner,
            "tonerstatus": toner_status,
            "cartridgemodel": cart,
            "tray1level": tray_lvl,
            "tray1maxcap": tray_max,
            "traytext": tray_text,
            "tray1status": "Unknown" if tray_lvl < 0 else ("Low" if tray_lvl < 20 else "OK"),
            "tray1approxpapercount": int((tray_lvl / 100) * tray_max) if tray_lvl >= 0 else "Unknown",
            "tray1maxcapacity": tray_max,
            # "toners": raw.get("toners", {}),
        }

        # Only include a list if we have errors; otherwise include a text field.
        # if error_messages:
        #     payload["errorLogs"] = error_messages
        # else:
        #     payload["errorText"] = "No errors found"

        sending_json = {
            "serialNumber": serial,
            "isOnline": True,
            "toners": raw.get("toners", {}),
            "totalPagesPrinted": total_pages,
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": raw.get("is_color_printer", False),
            "rawPayload": payload,
        }
        # Mirror error field at top level too (optional, easy to query server-side)
        if error_messages:
            sending_json["errorLogs"] = error_messages
        else:
            sending_json["errorText"] = "No errors found"

        print("sending_json:", json.dumps(sending_json, ensure_ascii=False)[:800], "...")
        if sending_json['totalPagesPrinted'] == -1 or sending_json['totalPagesPrinted'] == None:
            sending_json = {
            "serialNumber": "string",
            "totalPagesPrinted": 0,
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": False,
            "isOnline": False,
            "toners": {
                "black": {
                "level": 0,
                "status": "string",
                "desc": "string"
                },
                "cyan": {
                "level": 0,
                "status": "string",
                "desc": "string"
                },
                "magenta": {
                "level": 0,
                "status": "string",
                "desc": "string"
                },
                "yellow": {
                "level": 0,
                "status": "string",
                "desc": "string"
                }
            },
            "errorLogs": [
                "string"
            ],
            "rawPayload": {
                "additionalProp1": "string",
                "additionalProp2": "string",
                "additionalProp3": "string"
            }
            }
        print("webhook_url",webhook_url)
        ok, msg = _post_with_retry(webhook_url, sending_json)
        results.append((pid, ok, msg if ok else f"POST failed: {msg}"))

    return results

# ------------------------------
# Worker/GUI bits
# ------------------------------

from typing import Optional, Dict, Any





# def probe_canon_sheet_counters(ip: str, community: str, timeout: int = 2) -> Optional[Dict[str, int]]:
#     """Return Canon 'admin panel' style totals if available; else None."""
#     total = try_fetch_int(ip, CANON_TOTAL_SHEETS_OID, community, timeout)
#     a3    = try_fetch_int(ip, CANON_A3_SHEETS_OID, community, timeout)
#     a4    = try_fetch_int(ip, CANON_A4_SHEETS_OID, community, timeout)
#     # Basic sanity: need total, and at least one of the splits; if both splits present,
#     # they should approximately sum to total (some models also count other sizes).
#     if total is None:
#         return None
#     result = {"canon_total_sheets": total}
#     if a3 is not None: result["canon_a3_sheets"] = a3
#     if a4 is not None: result["canon_a4_sheets"] = a4
#     return result


# def choose_preferred_totals(generic_engine_total: Optional[int],
#                             vendor_totals: Optional[Dict[str, int]]) -> Dict[str, Any]:
#     """
#     Decide which number to publish. If vendor sheet totals exist, prefer them.
#     Always include both for transparency/debugging.
#     """
#     out = {
#         "engine_total_impressions": generic_engine_total,  # Printer-MIB
#         "counter_source": "printer_mib_engine"
#     }
#     if vendor_totals and "canon_total_sheets" in vendor_totals:
#         out.update({
#             "total_pages": vendor_totals["canon_total_sheets"],
#             "counter_source": "canon_sheets"
#         })
#         if "canon_a3_sheets" in vendor_totals: out["a3_pages"] = vendor_totals["canon_a3_sheets"]
#         if "canon_a4_sheets" in vendor_totals: out["a4_pages"] = vendor_totals["canon_a4_sheets"]
#     else:
#         # Fallback: use engine impressions as total_pages to keep API shape stable
#         out["total_pages"] = generic_engine_total
#     return out




class SNMPStatusWorker(QThread):
    finished = pyqtSignal(dict)
    def __init__(self, ip, community='public', parent=None):
        super().__init__(parent)
        self.ip = ip
        self.community = community
    def run(self):
        OIDS = {
            "total_pages":  "1.3.6.1.2.1.43.10.2.1.4.1.1",
            "toner_level":  "1.3.6.1.2.1.43.11.1.1.9.1.1",
            "cartridge_model":"1.3.6.1.2.1.43.11.1.1.6.1.1",
            "tray1_level":  "1.3.6.1.2.1.43.8.2.1.10.1.1",
            "tray1_maxcap": "1.3.6.1.2.1.43.8.2.1.9.1.1",
            "tray_list": "1.3.6.1.2.1.43.8.2.1.13",
            "sysDescr":    SYS_DESCR_OID,
            "sysObjectID": SYS_OBJECTID_OID,
        }
        data = {}
        for k, oid in OIDS.items():
            data[k] = fetch_snmp(self.ip, oid, self.community, timeout=2)

        # Detect vendor
        vendor = detect_vendor(data.get("sysDescr"), data.get("sysObjectID"))
        # print("detected vendor:", vendor)


        # generic_engine_total = None
        # try:
        #     generic_engine_total = int(data.get("engine_total_impressions"))
        # except Exception:
        #     pass
        # print("generic_engine_total", generic_engine_total)
        # if vendor == "canon":
        #     # 2) Vendor probes (Canon first; add Ricoh/Xerox probes similarly later)
        #     canon = probe_canon_sheet_counters(self.ip, self.community, timeout=2)
        #      # 3) Decide what to publish as "total_pages" (and include source + splits)
        #     totals = choose_preferred_totals(generic_engine_total, canon)
        #     data.update(totals)

        # Vendor-specific counters with Canon-style keys
        if vendor == "Canon":
            counters = probe_canon(self.ip, self.community, timeout=2)
        elif vendor == "Ricoh":
            counters = probe_ricoh(self.ip, self.community, timeout=2)
        elif vendor == "Xerox":
            counters = probe_xerox(self.ip, self.community, timeout=2)
        elif vendor == "Konica Minolta":
            counters = probe_konica_minolta(self.ip, self.community, timeout=2)
        else:
            # Unknown vendor: fallback to standard
            eng = as_int(data.get("engine_total_impressions"))
            counters = {
                "vendor": vendor,
                "total_pages": eng,
                "a3_pages": None,
                "a4_pages": None,
                "engine_total_impressions": eng,
                "counter_source": "printer_mib_engine",
                "debug_counter_oids": {
                    "printer_mib_engine_total": PRINTER_MIB_TOTAL_OID,
                },
            }

        # Merge counters into payload (keeping your existing fields)
        data.update(counters)
        print("data 1", data)
        # === NEW: trays ===
        # trays = fetch_trays(self.ip, self.community, timeout=2, retries=1)
        # data["tray_count"] = len(trays)
        # data["trays"] = trays





        color_info = probe_supplies_colors(self.ip, self.community, max_idx=10, timeout=2)
        data["is_color_printer"] = color_info["is_color"]
        data["toners"] = color_info["colors"]
        data["supplies_raw"] = color_info["raw"]

        # ERROR messages only (strings). Empty list means no errors; UI will show text.
        data["errorMessages"] = fetch_error_logs_generic_clone(self.ip, self.community, max_rows=50)
        data["alerts_raw"] = fetch_prt_alerts_direct(self.ip, self.community, timeout=2)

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
        self.l_errors = QLabel("Loading…")
        self.l_errors.setWordWrap(True)

        self.form.addRow("Total Pages:", self.l_total_pages)
        self.form.addRow("Toner Level (%):", self.l_toner)
        self.form.addRow("Cartridge:", self.l_cart)
        self.form.addRow("Tray #1 (level/max):", self.l_tray)
        self.form.addRow("Errors:", self.l_errors)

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
        self.l_errors.setText("Loading…")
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
        a3_pages       = self._to_int(d.get("a3_pages"), 0)
        a4_pages       = self._to_int(d.get("a4_pages"), 0)
        
        if toner < 0: toner_status = "Unknown"
        elif toner == 0: toner_status = "Empty"
        elif toner < 20: toner_status = "Low"
        elif toner < 60: toner_status = "Medium"
        else: toner_status = "Full"

        if tray_lvl < 0:
            tray_text = f"Unknown / {tray_max}"
        elif tray_lvl == 0:
            tray_text = f"Empty / {tray_max}"
            # tray_text = f"{tray_max} / {tray_max}"
        else:
            approx = int((tray_lvl/100) * tray_max)
            tray_text = f"{approx} / {tray_max}"

        self.l_total_pages.setText(str(total_pages))
        self.l_toner.setText(f"{toner} ({toner_status})" if toner >= 0 else "Unknown")
        self.l_cart.setText(str(cart))
        self.l_tray.setText(tray_text)

        errors = d.get("errorMessages") or []
        if errors:
            self.l_errors.setText("\n".join(errors))
        else:
            self.l_errors.setText("No errors found")

        payload = {
            "totalpages": total_pages,
            "a4pages": a4_pages,
            "a3pages": a3_pages,
            "tonerlevel": toner,
            "tonerstatus": toner_status,
            "cartridgemodel": cart,
            "tray1level": tray_lvl,
            "tray1maxcap": tray_max,
            "tray1status": "Unknown" if tray_lvl < 0 else ("Low" if tray_lvl < 20 else "OK"),
            "tray1approx_papercount": int((tray_lvl / 100) * tray_max) if tray_lvl >= 0 else "Unknown",
            "tray1maxcapacity": tray_max,
            
        }
        # if errors:
        #     payload["errorLogs"] = errors
        # else:
        #     payload["errorText"] = "No errors found"
        # "serialNumber": "WJU02427",
        sending_json = {
            "serialNumber": self.serial_number,
            "totalPagesPrinted": total_pages,
            "toners": d.get("toners", {}),
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": d.get("is_color_printer", False),
            "rawPayload": payload,
            "isOnline": True,
        }
        if errors:
            sending_json["errorLogs"] = errors
        else:
            sending_json["errorText"] = "No errors found"

        # if sending_json['totalPagesPrinted'] == -1:
        #     return False
        if sending_json['totalPagesPrinted'] == -1 or sending_json['totalPagesPrinted'] == None:
            sending_json = {
            "serialNumber": "string",
            "totalPagesPrinted": 0,
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": False,
            "isOnline": False,
            "toners": {
                "black": {
                "level": 0,
                "status": "string",
                "desc": "string"
                },
                "cyan": {
                "level": 0,
                "status": "string",
                "desc": "string"
                },
                "magenta": {
                "level": 0,
                "status": "string",
                "desc": "string"
                },
                "yellow": {
                "level": 0,
                "status": "string",
                "desc": "string"
                }
            },
            "errorLogs": [
                "string"
            ],
            "rawPayload": {
                "additionalProp1": "string",
                "additionalProp2": "string",
                "additionalProp3": "string"
            }
            }
        self.send_to_webhook(sending_json)

    def send_to_webhook(self, data: dict):
        try:
            headers = {"Content-Type": "application/json"}
            print("sending data",data)
            response = requests.post(WEBHOOK_URL, json=data, headers=headers, timeout=5)
            print("response:", response)
            if response.status_code == 200:
                print(f"✅ Data sent successfully to webhook: {response.text}")
            else:
                print(f"❌ Failed to send data. Status: {response.status_code}, Response: {response.text}")
        except Exception as e:
            print(f"🚨 Error sending data to webhook: {e}")

# ---- SchedulerWorker to avoid blocking UI on login ----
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
            dlg.resize(540, 340)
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

        # non-blocking scheduler install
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

    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()
