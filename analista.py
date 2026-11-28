import os, json, time, math, difflib, sys
from datetime import datetime, timezone
import requests

ODDS_KEY = os.environ["ODDS_API_KEY"]
FD_KEY   = os.environ["FOOTBALL_DATA_KEY"]
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
TG_CHAT  = os.environ["TELEGRAM_CHAT_ID"]
API, FD, STATE, CONFIG = "https://api.the-odds-api.com/v4", "https://api.football-data.org/v4", "state.json", "config.json"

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
        cand = norm(aliases[n])
        for t in teams:
            if norm(t) == cand: return t
    best, score = None, 0.0
    for t in teams:
        r = difflib.SequenceMatcher(None, n, norm(t)).ratio()
        if r > score: best, score = t, r
    return best if score >= 0.72 else None

def pois(k, lam):
    return math.exp(-lam) * lam**k / math.factorial(k)

def fetch_results():
    for url in (f"{FD}/competitions/PD/matches?season=2026",
                f"{FD}/competitions/PD/matches"):
        try:
            r = requests.get(url, headers={"X-Auth-Token": FD_KEY}, timeout=25)
            if r.status_code == 200:
                return r.json().get("matches", [])
            print("fd", r.status_code)
        except Exception as e:
            print("fd", e)
    return []

def build_stats(matches):
    st = {}
    for m in matches:
        if m.get("status") != "FINISHED": continue
        sc = m.get("score", {}).get("fullTime", {})
        h, a = sc.get("home"), sc.get("away")
        if h is None or a is None: continue
        ht, at = m["homeTeam"]["name"], m["awayTeam"]["name"]
        for t in (ht, at):
            st.setdefault(t, {"hf": 0, "ha": 0, "hn": 0, "af": 0, "aa": 0, "an": 0})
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
        ah = (d["hf"] / max(d["hn"], 1)) / lh
        dh = (d["ha"] / max(d["hn"], 1)) / la
        aa = (d["af"] / max(d["an"], 1)) / la
        da = (d["aa"] / max(d["an"], 1)) / lh
        n = d["hn"] + d["an"]
        k = n / (n + 6)
        out[t] = {"ah": 1 + (ah - 1) * k, "dh": 1 + (dh - 1) * k,
                  "aa": 1 + (aa - 1) * k, "da": 1 + (da - 1) * k}
    return {"lh": lh, "la": la, "teams": out}

def lambdas(r, home, away):
    h, a = r["teams"][home], r["teams"][away]
    return (r["lh"] * h["ah"] * a["da"], r["la"] * a["aa"] * h["dh"])

def over_prob(lam_h, lam_a, line):
    total = lam_h + lam_a
    under = sum(pois(k, total) for k in range(int(math.floor(line)) + 1))
    return 1 - under

def fair_two(odds):
    inv = [1/o for o in odds]
    s = sum(inv)
    return [i/s for i in inv]

def kelly(p, o, cfg):
    f = (p*o - 1) / (o - 1) if o > 1 else 0
    f = max(0.0, f) * cfg["kelly_fraction"]
    return min(f * 100, cfg["max_stake_pct"])

def analyze_event(ev, r, cfg):
    home = match_team(ev["home_team"], r["teams"], cfg.get("aliases", {}))
    away = match_team(ev["away_team"], r["teams"], cfg.get("aliases", {}))
    if not home or not away: return None
    lh, la = lambdas(r, home, away)
    lines = {}
    for bm in ev.get("bookmakers", []):
        for m in bm.get("markets", []):
            for o in m.get("outcomes", []):
                if o.get("point") is None: continue
                lines.setdefault(o["point"], {}).setdefault(o["name"], []).append(o["price"])
    out = []
    for pt, sides in lines.items():
        if "Over" not in sides or "Under" not in sides: continue
        med_o = sorted(sides["Over"])[len(sides["Over"])//2]
        med_u = sorted(sides["Under"])[len(sides["Under"])//2]
        p_over, p_under = fair_two([med_o, med_u])
        mp = over_prob(lh, la, pt)
        for name, med, fairp, mp_ in (("Over", med_o, p_over, mp), ("Under", med_u, p_under, 1-mp)):
            edge = mp_ - fairp
            if edge >= cfg["edge_min"] and cfg["odds_min"] <= med <= cfg["odds_max"]:
                out.append({"line": pt, "side": name, "odds": med, "fair": fairp,
                            "model": mp_, "edge": edge, "stake": kelly(mp_, med, cfg)})
    return {"home": home, "away": away, "lh": lh, "la": la, "bets": sorted(out, key=lambda x: -x["edge"])}

def run_scan(cfg, st):
    r = requests.get(f"{API}/sports/{cfg['league']}/odds/?apiKey={ODDS_KEY}"
                     f"&regions={cfg['region']}&markets={cfg['market']}&oddsFormat=decimal", timeout=25)
    print("http", r.status_code, "creditos:", r.headers.get("x-requests-remaining", "?"))
    if r.status_code != 200: return
    events = r.json()
    matches = st.get("matches") or fetch_results()
    st["matches"] = matches; st["matches_ts"] = time.time()
    rk = ratings(build_stats(matches), cfg)
    if not rk: print("sin datos suficientes"); return
    lo, hi = cfg["window_h"]
    now = time.time(); sent = 0
    for ev in events:
        h = (datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")).timestamp() - now) / 3600
        if h < lo or h > hi: continue
        a = analyze_event(ev, rk, cfg)
        if not a or not a["bets"]: continue
        for b in a["bets"][:1]:
            msg = (f"<b>VALOR {b['edge']*100:+.1f}% · {b['side']} {b['line']}</b>\n\n"
                   f"{a['home']} vs {a['away']}\n"
                   f"Cuota {b['odds']:.2f} · justa {1/b['fair']:.2f}\n"
                   f"Modelo {b['model']*100:.0f}% · mercado {b['fair']*100:.0f}%\n"
                   f"xG estimados {a['lh']:.2f} - {a['la']:.2f} · stake {b['stake']:.1f}%")
            tg(msg); sent += 1
            st.setdefault("log", []).append({"ts": now, "match": f"{a['home']} vs {a['away']}",
                                             "bet": f"{b['side']} {b['line']}", "odds": b["odds"],
                                             "edge": round(b["edge"], 4), "stake": round(b["stake"], 2)})
        if sent >= cfg["max_alerts"]: break
    print("enviadas", sent)

def cmd_analiza(cfg, st, text):
    name = text.replace("/analiza", "").strip()
    if len(name) < 3: tg("Uso: /analiza nombre del equipo"); return
    matches = st.get("matches") or fetch_results()
    rk = ratings(build_stats(matches), cfg)
    if not rk: tg("Sin datos suficientes esta temporada."); return
    team = match_team(name, rk["teams"], cfg.get("aliases", {}))
    if not team: tg(f"No encuentro a «{name}»."); return
    r = requests.get(f"{API}/sports/{cfg['league']}/odds/?apiKey={ODDS_KEY}"
                     f"&regions={cfg['region']}&markets={cfg['market']}&oddsFormat=decimal", timeout=25)
    if r.status_code != 200: tg(f"Error de cuotas {r.status_code}"); return
    for ev in r.json():
        if team not in (ev["home_team"], ev["away_team"]): continue
        a = analyze_event(ev, rk, cfg)
        if not a: continue
        head = f"<b>{a['home']} vs {a['away']}</b>\nxG {a['lh']:.2f} - {a['la']:.2f}\n"
        if not a["bets"]: tg(head + "\nSin valor por encima del umbral."); return
        body = "\n".join(f"{b['side']} {b['line']} @ {b['odds']:.2f} · valor {b['edge']*100:+.1f}% · stake {b['stake']:.1f}%" for b in a["bets"])
        tg(head + "\n" + body); return
    tg(f"Sin partido próximo para {team}.")

def poll(cfg, st):
    off = st.get("offset", 0)
    try:
        r = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates?offset={off+1}&timeout=0", timeout=20)
        for u in r.json().get("result", []):
            st["offset"] = u["update_id"]
            m = u.get("message", {})
            if str(m.get("chat", {}).get("id")) != str(TG_CHAT): continue
            t = m.get("text", "")
            if t.startswith("/analiza"): cmd_analiza(cfg, st, t)
            elif t.startswith("/hoy"):
                tg("Analizando la jornada, dame un minuto..."); run_scan(cfg, st)
            elif t.startswith("/start"):
                tg("Comandos:\n/hoy - escanea la jornada\n/analiza equipo - analiza un partido")
    except Exception as e:
        print("poll", e)

def main():
    cfg = load(CONFIG, None)
    if not cfg: print("sin config"); return
    st = load(STATE, {})
    poll(cfg, st)
    now = datetime.now(timezone.utc)
    if now.hour in cfg["scan_hours"] and now.minute < 30:
        run_scan(cfg, st)
    save(st)

if __name__ == "__main__":
    main()
