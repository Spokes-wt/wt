#!/usr/bin/env python3
"""Wheel-results chart series (wheel only; merger swap excluded).
data.json -> "wheel_chart": {start, nq_base, goal_per_week, points:[{d, real, unr, nq, spcx, src}]}
 real = realized wheel income (closed, non-assigned puts/calls) through that day.
 unr  = open options (credit - that day's mark) x qty x 100  +  wheel share lots (close - net basis) x shares.
        null = UNKNOWN (no saved option mark that day) -> drawn as a gray tick, never as zero.
 nq   = Nasdaq Composite % change vs the Oct 1 close.
update(data) is called by refresh.py: upserts only the latest trading day from live marks/closes.
'python3 wheel_chart.py rebuild' reconstructs history from git (last commit of each day) + Yahoo daily closes."""
import json, datetime, urllib.request, urllib.parse, subprocess, pathlib, sys
D = pathlib.Path(__file__).resolve().parent
START = "2026-10-01"
UA = {"User-Agent": "Mozilla/5.0"}

def daily(t, period1=None):
    q = {"interval": "1d"}
    if period1: q.update(period1=str(period1), period2=str(int(datetime.datetime.now().timestamp()) + 86400))
    else: q["range"] = "5d"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(t)}?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        res = json.load(r)["chart"]["result"][0]
    off = res["meta"].get("gmtoffset", -18000)
    out = {}
    for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is None: continue
        out[datetime.datetime.utcfromtimestamp(ts + off).date().isoformat()] = c
    return out

def realized(closed, d):
    return round(sum(c.get("realized") or 0 for c in closed
                     if c.get("outcome") != "assigned" and c.get("closed") and c["closed"] <= d), 2)

def opt_unr(opts, marks):
    """opts: list of dicts with id/credit/qty. marks: id->mark. None if any mark missing."""
    u = 0.0
    for p in opts:
        m = marks.get(p["id"])
        if m is None: return None
        u += (p["credit"] - m) * (p.get("qty") or 1) * 100
    return u

def share_unr(lots, spot):
    return sum((spot - b) * n for n, b in lots)

def pt(d, real, unr, nq, spcx, src):
    return {"d": d, "real": real, "unr": None if unr is None else round(unr, 2),
            "nq": None if nq is None else round(nq, 3), "spcx": None if spcx is None else round(spcx, 2), "src": src}

def update(data):
    """Upsert the latest trading day's point. Never touches earlier days."""
    wc = data.get("wheel_chart")
    if not wc or not wc.get("nq_base"): print("wheel_chart: missing; run rebuild"); return
    try:
        sp, nq = daily("SPCX"), daily("^IXIC")
    except Exception as e:
        print("wheel_chart: yahoo fail", e); return
    if not sp: return
    d = max(sp)
    if d < wc.get("start", START): return
    spot = sp[d]
    nqc = nq.get(d)
    real = realized(data.get("closed") or [], d)
    opts = [p for p in data.get("positions") or [] if p.get("credit") is not None]
    ou = opt_unr(opts, {p["id"]: p.get("mark") for p in opts})
    lots = [(a["shares"], a["basis"]) for a in data.get("assigned") or []
            if (a.get("lot_type") or "wheel") == "wheel" and a.get("ticker") == "SPCX" and (a.get("assigned") or "") <= d]
    unr = None if ou is None else ou + share_unr(lots, spot)
    p = pt(d, real, unr, None if nqc is None else (nqc / wc["nq_base"] - 1) * 100, spot, "live")
    pts = [x for x in wc.get("points", []) if x["d"] != d] + [p]
    wc["points"] = sorted(pts, key=lambda x: x["d"])
    print("wheel_chart point", p)

# ---------- one-off history reconstruction ----------
LOTS = [  # (from, to_inclusive, [(shares, net basis)]) wheel share lots; swap-back 900 excluded
    ("2026-11-06", "2026-11-19", [(200, 141.35), (600, 140.25)]),
    ("2026-11-20", "2026-11-24", [(200, 141.35), (600, 140.25), (200, 148.00)]),
    ("2026-11-25", "2026-11-30", [(200, 141.35), (600, 140.25), (200, 148.00), (100, 140.73), (200, 139.45), (300, 137.50)]),
    ("2026-12-01", "9999-12-31", [(200, 141.35), (100, 140.73), (200, 139.45), (300, 137.50)]),
]
def lots_on(d):
    for a, b, l in LOTS:
        if a <= d <= b: return l
    return []

def git(*a): return subprocess.run(["git", *a], cwd=D, capture_output=True, text=True, check=True).stdout

def rebuild():
    data = json.loads((D / "data.json").read_text())
    p1 = int(datetime.datetime(2026, 9, 25).timestamp())
    sp, nq = daily("SPCX", p1), daily("^IXIC", p1)
    base = nq[START]
    # last commit of each day (by commit timestamp, ET date)
    last = {}
    for ln in git("log", "--format=%H %ct %ci", "--", "data.json").splitlines():
        h, ct, ci = ln.split(" ", 2)
        d = ci[:10]
        if d not in last or int(ct) > last[d][1]: last[d] = (h, int(ct))
    puts = [c for c in data.get("closed") or []] + [p for p in data.get("positions") or []]
    pts = []
    for d in sorted(x for x in sp if x >= START):
        real = realized(data.get("closed") or [], d)
        opn = [p for p in puts if p.get("opened") and p["opened"] <= d and not (p.get("closed") and p["closed"] <= d)]
        unr = None
        if d in last:
            try:
                old = json.loads(git("show", f"{last[d][0]}:data.json"))
                marks = {p.get("id"): p.get("mark") for p in old.get("positions") or []}
                ou = opt_unr(opn, marks)
                if ou is not None: unr = ou + share_unr(lots_on(d), sp[d])
                else: print("missing mark", d, [p["id"] for p in opn if marks.get(p["id"]) is None])
            except Exception as e:
                print("git fail", d, e)
        pts.append(pt(d, real, unr, (nq[d] / base - 1) * 100 if d in nq else None, sp[d], "recon"))
    data["wheel_chart"] = {"start": START, "nq_base": round(base, 2), "goal_per_week": 1000,
                           "note": "Wheel only; merger swap excluded. unr null = no saved option marks that day.",
                           "points": pts}
    (D / "data.json").write_text(json.dumps(data, indent=1))
    for p in pts: print(p["d"], p["real"], p["unr"], None if p["unr"] is None else round(p["real"] + p["unr"]), p["nq"], p["spcx"])

if __name__ == "__main__" and sys.argv[1:] == ["rebuild"]:
    rebuild()
