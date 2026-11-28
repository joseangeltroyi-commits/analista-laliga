import os, json, time, math, difflib, sys
from datetime import datetime, timezone
import requests

ODDS_KEY = os.environ["ODDS_API_KEY"]
FD_KEY   = os.environ["FOOTBALL_DATA_KEY"]
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
TG_CHAT  = os.environ["TELEGRAM_CHAT_ID"]
API, FD, STATE, CONFIG = "https://api.the-odds-api.com/v4", "https://api.football-data.org/v4", "state.json", "config.json"
N = 9
H1 = 0.44

def load(p, d):
    try:
        with open(p) as f: return json.load(f)
    except Exception: return d

def save(s):
    with open(STATE, "w") as f: json.dump(s, f)

def tg(text):
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                            "disable_web_page_preview": True}, timeout=15)
    except Exception as e:
        print("tg", e, file=sys.stderr)

def norm(s):
    return (s.lower().replace(".", "").replace(",", "")
            .replace("de ", "").replace("del ", "").replace("cf ", "")
            .replace("fc ", "").replace("ud ", "").replace("cd ", "").strip())

def match_team(name, teams, aliases):
    n = norm(name)
    if n in aliases:
        c = norm(aliases[n])
        for t in teams:
            if norm(t) == c: return t
    best, sc = None, 0.0
    for t in teams:
        r = difflib.SequenceMatcher(None, n, norm(t)).ratio()
        if r > sc: best, sc = t, r
    return best if sc >= 0.72 else None

def pois(k, lam):
    return math.exp(-lam) * lam**k / math.factorial(k)

def fetch_results():
    for url in (f"{FD}/competitions/PD/matches?season=2026", f"{FD}/competitions/PD/matches"):
        try:
            r = requests.get(url, headers={"X-Auth-Token": FD_KEY}, timeout=25)
            if r.status_code == 200: return r.json().get("matches", [])
            print("fd", r.status_code)
        except Exception as e: print("fd", e)
    return []

def build_stats(matches):
    st = {}
    for m in matches:
        if m.get("status") != "FINISHED": continue
        s = m.get("score", {}).get("fullTime", {})
        h, a = s.get("home"), s.get("away")
        if h is None or a is None: continue
        ht, at = m["homeTeam"]["name"], m["awayTeam"]["name"]
        for t in (ht, at): st.setdefault(t, {"hf":0,"ha":0,"hn":0,"af":0,"aa":0,"an":0})
        st[ht]["hf"] += h; st[ht]["ha"] += a; st[ht]["hn"] += 1
        st[at]["af"] += a; st[at]["aa"] += h; st[at]["an"] += 1
    return st

def ratings(st, cfg):
    teams = [t for t, d in st.items() if d["hn"] + d["an"] >= cfg["min_matches"]]
    if not teams: return None
    lh = sum(d["hf"] for d in st.values()) / max(sum(d["hn"] for d in st.values()), 1)
    la = sum(d["af"] for d in st.values()) / max(sum(d["an"] for d in st.values()), 1)
    if lh <= 0 or la <= 0: return None
    out = {}
    for t in teams:
        d = st[t]
        ah = (d["hf"]/max(d["hn"],1))/lh; dh = (d["ha"]/max(d["hn"],1))/la
        aa = (d["af"]/max(d["an"],1))/la; da = (d["aa"]/max(d["an"],1))/lh
        n = d["hn"] + d["an"]; k = n/(n+6)
        out[t] = {"ah":1+(ah-1)*k, "dh":1+(dh-1)*k, "aa":1+(aa-1)*k, "da":1+(da-1)*k}
    return {"lh": lh, "la": la, "teams": out}

def matrix(lh, la):
    return [[pois(i, lh) * pois(j, la) for j in range(N+1)] for i in range(N+1)]

def fair(odds):
    inv = [1/o for o in odds]; s = sum(inv)
    return [i/s for i in inv]

def kelly(p, o, cfg):
    f = (p*o - 1)/(o-1) if o > 1 else 0
    return min(max(0.0, f) * cfg["kelly_fraction"] * 100, cfg["max_stake_pct"])

def med(v):
    v = sorted(v); return v[len(v)//2]

def split_line(L):
    return [L-0.25, L+0.25] if abs(L*2 - round(L*2)) > 1e-9 else [L]

def ah_win_push(m, L, home=True):
    w = p = 0.0
    for l in split_line(L):
        for i, row in enumerate(m):
            for j, pr in enumerate(row):
                marg = (i - j) + l if home else (j - i) - l
                if marg > 1e-9: w += pr
                elif abs(marg) <= 1e-9: p += pr
    n = len(split_line(L))
    return w/n, p/n

def collect(ev):
    lines = {}
    for bm in ev.get("bookmakers", []):
        for mk in bm.get("markets", []):
            for o in mk.get("outcomes", []):
                lines.setdefault((mk["key"], o.get("point"), o["name"]), []).append(o["price"])
    return lines

def candidates(m, mh, ev, cfg, lines):
    out = []

    def add(key, label, nm, pt, prices, model):
        if not prices: return
        o = med(prices)
        if not (cfg["odds_min"] <= o <= cfg["odds_max"]): return
        out.append({"key": key, "label": label, "nm": nm, "pt": pt,
                    "odds": o, "model": model, "books": len(prices)})

    H = sum(m[i][j] for i in range(N+1) for j in range(N+1) if i > j)
    D = sum(m[i][i] for i in range(N+1))
    A = sum(m[i][j] for i in range(N+1) for j in range(N+1) if i < j)

    if ("h2h", None, "Home") in lines:
        add("h2h", f"Gana {ev['home_team']}", "Home", None, lines[("h2h",None,"Home")], H)
        add("h2h", "Empate", "Draw", None, lines[("h2h",None,"Draw")], D)
        add("h2h", f"Gana {ev['away_team']}", "Away", None, lines[("h2h",None,"Away")], A)
    if ("draw_no_bet", None, "Home") in lines:
        s = H + A or 1
        add("draw_no_bet", f"Gana {ev['home_team']} sin empate", "Home", None, lines[("draw_no_bet",None,"Home")], H/s)
        add("draw_no_bet", f"Gana {ev['away_team']} sin empate", "Away", None, lines[("draw_no_bet",None,"Away")], A/s)
    if ("btts", None, "Yes") in lines:
        ph = 1 - sum(m[0]); pa = 1 - sum(r[0] for r in m)
        add("btts", "Ambos marcan: sí", "Yes", None, lines[("btts",None,"Yes")], ph*pa)
        add("btts", "Ambos marcan: no", "No", None, lines[("btts",None,"No")], 1-ph*pa)

    for (mk, pt, nm), pr in lines.items():
        if pt is None: continue
        if mk == "totals" and nm in ("Over", "Under"):
            over = 1 - sum(m[i][j] for i in range(N+1) for j in range(N+1) if i+j <= int(pt))
            add("totals", (f"Más de {pt}" if nm == "Over" else f"Menos de {pt}"), nm, pt, pr,
                over if nm == "Over" else 1-over)
        if mk == "spreads" and nm in ("Home", "Away"):
            w, p = ah_win_push(m, pt, nm == "Home")
            who = ev["home_team"] if nm == "Home" else ev["away_team"]
            add("spreads", f"Hándicap {pt:+.2f} {who}", nm, pt, pr, w + p/med(pr))

    for (mk, pt, nm), pr in lines.items():
        if mk != "correct_score": continue
        try:
            i, j = [int(x) for x in nm.replace("-", ":").split(":")]
        except Exception:
            continue
        if i <= N and j <= N:
            add("correct_score", f"Resultado {i}:{j}", nm, None, pr, m[i][j])

    if mh:
        Hh = sum(mh[i][j] for i in range(N+1) for j in range(N+1) if i > j)
        Dh = sum(mh[i][i] for i in range(N+1))
        Ah = sum(mh[i][j] for i in range(N+1) for j in range(N+1) if i < j)
        if ("h2h_h1", None
