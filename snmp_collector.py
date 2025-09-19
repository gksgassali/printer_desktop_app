import argparse, json, sqlite3, time
from pathlib import Path
import requests

# --- SNMPv1 helper via puresnmp (explicit v1) ---
import asyncio
from puresnmp import Client, V1, PyWrapper
import ipaddress, unicodedata
import requests
import json
from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
    ObjectType, ObjectIdentity, get_cmd,
)
WEBHOOK_URL = "https://dev-gateway.onzitr.com/api/customer/Product/InsertPrinterStats"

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

def snmp_get_v1(ip: str, oid: str, community: str = "public",
               timeout: int = 2, retries: int = 1) -> str:
    async def _aget():
        # DEBUG what we actually got
        # debug_ip("RAW IP", ip)
        safe_ip = strict_ipv4(ip)
        # debug_ip("SANITIZED IP", safe_ip)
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

# Common Printer-MIB OIDs (adjust per model as needed)
OIDS = {
    "total_pages":   "1.3.6.1.2.1.43.10.2.1.4.1.1",  # prtMarkerLifeCount
    "toner_level":   "1.3.6.1.2.1.43.11.1.1.9.1.1",  # prtMarkerSuppliesLevel.1.1
    "cart_desc":     "1.3.6.1.2.1.43.11.1.1.6.1.1",  # prtMarkerSuppliesDescription.1.1
    "tray1_level":   "1.3.6.1.2.1.43.8.2.1.10.1.1",  # prtInputCurrentLevel.1.1
    "tray1_maxcap":  "1.3.6.1.2.1.43.8.2.1.9.1.1",   # prtInputMaxCapacity.1.1
}

def _to_int(val, default):
    try:
        return int(val)
    except:
        return default

def normalize(raw: dict):
    total_pages = _to_int(raw.get("total_pages"), -1)
    toner       = _to_int(raw.get("toner_level"), -1)
    tray_max    = _to_int(raw.get("tray1_maxcap"), 250)
    tray_lvl    = _to_int(raw.get("tray1_level"), -3)

    if toner < 0: toner_status = "Unknown"
    elif toner == 0: toner_status = "Empty"
    elif toner < 20: toner_status = "Low"
    elif toner < 60: toner_status = "Medium"
    else: toner_status = "Full"

    if tray_lvl < 0:
        tray_status, approx_paper = "Unknown", "Unknown"
    elif tray_lvl == 0:
        tray_status, approx_paper = "OK", tray_max
    else:
        tray_status  = "Low" if tray_lvl < 20 else "OK"
        approx_paper = int((tray_lvl / 100) * tray_max)

    raw["total_pages_printed"] = total_pages
    raw["toner_status"] = toner_status
    raw["toner_status"] = tray_status
    raw["toner_level"] = tray_lvl
    raw["tray1_maxcap"] = tray_max
    raw["tray_1_approx_paper_count"] = approx_paper
    raw["tray_1_max_capacity"] = tray_max
    raw["is_color_printer"] = raw.get("is_color_printer", False)
    raw["toners"] = raw.get("toners", {}),
    raw['cartridge_model'] = raw.get("cart_desc", "Unknown")
    return raw

def read_printers(db_path: str):
    with sqlite3.connect(db_path, timeout=5) as conn:
        cur = conn.cursor()
        # Adjust to your schema if needed
        # cur.execute("SELECT id, printer_name, ip_address,serial_number FROM printers WHERE ip_address IS NOT NULL")
        cur.execute("SELECT ip_address,serial_number FROM printers WHERE ip_address IS NOT NULL")
        return cur.fetchall()

def collect_for_ip(ip: str, community: str):
    data = {}
    for key, oid in OIDS.items():
        data[key] = snmp_get_v1(ip, oid, community=community)
    return data

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--webhook", required=True)
    ap.add_argument("--community", default="public")
    ap.add_argument("--log", default=str(Path.home() / ".PrinterSNMPHourly.log"))
    args = ap.parse_args()

    printers = read_printers(args.db)
    ts = int(time.time())

    for ip, serial_number in printers:
        raw = collect_for_ip(ip, args.community)
        # mark SNMP errors explicitly
        for k, v in list(raw.items()):
            if isinstance(v, str) and v.startswith("__SNMP_ERROR__"):
                raw[k] = None
                raw[k + "_error"] = v.replace("__SNMP_ERROR__:", "")
        data = normalize(raw)
        payload = {"ts": ts,"serial_number":serial_number, "ip": ip, **normalize(raw)}
        payload = {
            "total_pages": data['total_pages_printed'],
            "toner_level": toner,
            "toner_status": data['toner_status'],
            "cartridge_model": cart,
            "tray1_level": tray_lvl,
            "tray1_maxcap": tray_max,
            "tray1_status": "Unknown" if tray_lvl < 0 else ("Low" if tray_lvl < 20 else "OK"),
            "tray1_approx_paper_count": int((tray_lvl / 100) * tray_max) if tray_lvl >= 0 else "Unknown",
            "tray1_max_capacity": tray_max,
            "toners":d.get("toners", {}),
        }
        sending_json = {
            "serialNumber":serial_number,
            "totalPagesPrinted": data['total_pages_printed'],
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": data.get("is_color_printer", False),
            "rawPayload":payload
        }
        
        try:
            headers = {"Content-Type": "application/json"}
            response = requests.post(WEBHOOK_URL, json=sending_json, headers=headers, timeout=5)
            print("response:", response)
            if response.status_code == 200:
                print(f"✅ Data sent successfully to webhook: {response.text}")
            else:
                print(f"❌ Failed to send data. Status: {response.status_code}, Response: {response.text}")
        except Exception as e:
            print(f"🚨 Error sending data to webhook: {e}")
        # try:
        #     r = requests.post(args.webhook, json=payload, timeout=10)
        #     with open(args.log, "a", encoding="utf-8") as fh:
        #         fh.write(f"{time.asctime()} [{ip}] {r.status_code} {json.dumps(payload)}\n")
        # except Exception as e:
        #     with open(args.log, "a", encoding="utf-8") as fh:
        #         fh.write(f"{time.asctime()} [{ip}] WEBHOOK_ERROR {e}\n")

if __name__ == "__main__":
    main()