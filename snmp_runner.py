import argparse, time, json, sqlite3, requests, sys
from pathlib import Path
from register_login import WEBHOOK_URL,probe_supplies_colors,fetch_snmp,strict_ipv4,DB_PATH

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

def collect_once_and_push(db_path: str, webhook_url: str, community: str = "public"):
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
        print("row 1",rows)

    # 2) loop printers, fetch SNMP & push
    results = []
    for pid, name, ip_raw, model, serial in rows:
        try:
            ip = strict_ipv4(ip_raw)
        except Exception as e:
            results.append((pid, False, f"Bad IP: {ip_raw} -> {e}"))
            continue

        # base OIDs (you already use these in the UI)
        OIDS = {
            "total_pages":  "1.3.6.1.2.1.43.10.2.1.4.1.1",
            "toner_level":  "1.3.6.1.2.1.43.11.1.1.9.1.1",
            "cartridge_model": "1.3.6.1.2.1.43.11.1.1.6.1.1",
            "tray1_level":  "1.3.6.1.2.1.43.8.2.1.10.1.1",
            "tray1_maxcap": "1.3.6.1.2.1.43.8.2.1.9.1.1",
        }

        raw = {}
        for k, oid in OIDS.items():
            raw[k] = fetch_snmp(ip, oid, community=community, timeout=3)

        # color toners
        color_info = probe_supplies_colors(ip, community=community, max_idx=10, timeout=3)
        raw["is_color_printer"] = color_info["is_color"]
        raw["toners"] = color_info["colors"]   # {black/cyan/magenta/yellow: {level,status,desc}}

        # normalize a few for top-level convenience
        def _to_int_safe(v, default=None):
            try: return int(v)
            except: return default

        total_pages = _to_int_safe(raw.get("total_pages"), -1)
        tray_max    = _to_int_safe(raw.get("tray1_maxcap"), 250)
        tray_lvl    = _to_int_safe(raw.get("tray1_level"), -3)
        toner = _to_int_safe(raw.get("toner_level"), -1)
        cart = raw.get("cartridge_model")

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

        # build payload you want at the webhook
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
            "toners":raw.get("toners", {}),
        }
        sending_json = {
            "serialNumber":serial,
            "totalPagesPrinted": total_pages,
            "blackTonerLevel": 0,
            "cyanTonerLevel": 0,
            "magentaTonerLevel": 0,
            "yellowTonerLevel": 0,
            "isColorPrinter": raw.get("is_color_printer", False),
            "rawPayload":payload
        }
        print("sending_json 1",sending_json)
        ok, msg = _post_with_retry(webhook_url, sending_json)
        results.append((pid, ok, msg if ok else f"POST failed: {msg}"))

    return results

def main():
    parser = argparse.ArgumentParser(description="Run SNMP collection once and push to a webhook")
    parser.add_argument("--db", default=str(DB_PATH), help="Path to SQLite DB")
    parser.add_argument("--webhook", default=WEBHOOK_URL, help="Webhook URL")
    parser.add_argument("--community", default="public", help="SNMP community (v1)")
    parser.add_argument("--log", help="Path to append logs", default=None)
    args = parser.parse_args()

    res = collect_once_and_push(args.db, args.webhook, args.community)
    # for pid, ok, msg in res:
    #     print(f"[{pid}] {'OK' if ok else 'FAIL'} - {msg}")

if __name__ == "__main__":
    main()

# def run_collector_cli():
#     parser = argparse.ArgumentParser(description="Run SNMP collection once and push to a webhook")
#     parser.add_argument("--db", default=str(DB_PATH), help="Path to SQLite DB")
#     parser.add_argument("--webhook", default=WEBHOOK_URL, help="Webhook URL")
#     parser.add_argument("--community", default="public", help="SNMP community (v1)")
#     args = parser.parse_args()

#     res = collect_once_and_push(args.db, args.webhook, args.community)
#     for pid, ok, msg in res:
#         print(f"[{pid}] {'OK' if ok else 'FAIL'} - {msg}")