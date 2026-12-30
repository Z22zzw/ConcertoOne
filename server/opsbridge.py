#!/usr/bin/env python3
"""Bridge VPS opsbridge queue (/srv/opsbridge/opsbridge.db) into Concerto status.

Read-only. Unknown when DB missing; never fabricates numbers.
Acceptance and payout stay separate fields.
"""
import os, sqlite3

DB = os.environ.get("OPSBRIDGE_DB", "/srv/opsbridge/opsbridge.db")

def get_opsbridge():
    if not os.path.exists(DB):
        return {"status": "unknown", "reason": "opsbridge db missing", "orders": []}
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=3)
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute("SELECT * FROM orders ORDER BY updated DESC LIMIT 50")]
        con.close()
    except Exception as e:
        return {"status": "unknown", "reason": str(e)[:120], "orders": []}
    awaiting = [r for r in rows if str(r.get("status","")).upper().startswith("AWAITING")]
    total = round(sum(float(r.get("amount") or r.get("price") or 0) for r in awaiting), 2)
    return {"status": "ok", "orders": rows, "awaiting_count": len(awaiting),
            "awaiting_total_usd": total, "paid_total_usd": None}

if __name__ == "__main__":
    import json; print(json.dumps(get_opsbridge(), ensure_ascii=False)[:500])
