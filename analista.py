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
        if ("h2h_h1", None, "Home") in lines:
            add("h2h_h1", f"Gana {ev['home_team']} al descanso", "Home", None, lines[("h2h_h1",None,"Home")], Hh)
            add("h2h_h1", "Empate al descanso", "Draw", None, lines[("h2h_h1",None,"Draw")], Dh)
            add("h2h_h1", f"Gana {ev['away_team']} al descanso", "Away", None, lines[("h2h_h1",None,"Away")], Ah)
        if ("btts_h1", None, "Yes") in lines:
            ph = 1 - sum(mh[0]); pa = 1 - sum(r[0] for r in mh)
            add("btts_h1", "Ambos marcan en el primer tiempo: sí", "Yes", None, lines[("btts_h1",None,"Yes")], ph*pa)
            add("btts_h1", "Ambos marcan en el primer tiempo: no", "No", None, lines[("btts_h1",None,"No")], 1-ph*pa)
        for (mk, pt, nm), pr in lines.items():
            if mk != "totals_h1" or pt is None or nm not in ("Over", "Under"): continue
            over = 1 - sum(mh[i][j] for i in range(N+1) for j in range(N+1) if i+j <= int(pt))
            add("totals_h1", (f"Más de {pt} al descanso" if nm == "Over" else f"Menos de {pt} al descanso"), nm, pt, pr,
                over if nm == "Over" else 1-over)
    return out

def analyze_event(ev, r, cfg):
    home = match_team(ev["home_team"], r["teams"], cfg.get("aliases", {}))
    away = match_team(ev["away_team"], r["teams"], cfg.get("aliases", {}))
    if not home or not away: return None
    hh, aa = r["teams"][home], r["teams"][away]
    lh = r["lh"] * hh["ah"] * aa["da"]; la = r["la"] * aa["aa"] * hh["dh"]
    m = matrix(lh, la); mh = matrix(lh*H1, la*H1)
    lines = collect(ev)
    pairs = {}
    for (k, pt, nm), pr in lines.items():
        pairs.setdefault((k, pt), {})[nm] = pr

    bets = []
    for c in candidates(m, mh, ev, cfg, lines):
        group = pairs.get((c["key"], c["pt"]), {})
        names = list(group.keys())
        if len(names) < 2 or c["nm"] not in names: continue
        fp = fair([med(group[x]) for x in names])[names.index(c["nm"])]
        edge = c["model"] - fp
        if edge >= cfg["edge_min"]:
            bets.append({**c, "fair": fp, "edge": edge, "stake": kelly(c["model"], c["odds"], cfg)})
    return {"home": home, "away": away, "lh": lh, "la": la, "lg": (r["lh"], r["la"]),
            "hh": hh, "aa": aa, "bets": sorted(bets, key=lambda x: -x["edge"])}

def justif(a, b):
    hn, an = max(a["hh"]["hn"], 1), max(a["aa"]["an"], 1)
    return "\n".join([
        f"Casa: {a['hh']['hf']/hn:.2f} a favor · {a['hh']['ha']/hn:.2f} en contra en {a['hh']['hn']} partidos",
        f"Fuera: {a['aa']['af']/an:.2f} a favor · {a['aa']['aa']/an:.2f} en contra en {a['aa']['an']} partidos",
        f"Media de la liga: {a['lg'][0]:.2f} / {a['lg'][1]:.2f}",
        f"Goles esperados del modelo: {a['lh']:.2f} - {a['la']:.2f}",
        f"Probabilidad modelo {b['model']*100:.0f}% contra mercado {b['fair']*100:.0f}%",
        f"Cuotas de {b['books']} casas" + (" (pocas, menos fiable)" if b["books"] < 4 else "")])

def run_scan(cfg, st):
    r = requests.get(f"{API}/sports/{cfg['league']}/odds/?apiKey={ODDS_KEY}"
                     f"&regions={cfg['region']}&markets={cfg['market']}&oddsFormat=decimal", timeout=30)
    print("http", r.status_code, "creditos:", r.headers.get("x-requests-remaining", "?"))
    if r.status_code != 200: return
    events = r.json()
    matches = st.get("matches") or fetch_results()
    st["matches"] = matches
    rk = ratings(build_stats(matches), cfg)
    if not rk: print("sin datos suficientes"); return
    lo, hi = cfg["window_h"]; now = time.time(); sent = 0
    for ev in events:
        h = (datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")).timestamp() - now) / 3600
        if h < lo or h > hi: continue
        a = analyze_event(ev, rk, cfg)
        if not a or not a["bets"]: continue
        for b in a["bets"][:1]:
            msg = (f"<b>VALOR {b['edge']*100:+.1f}%</b>\n\n"
                   f"{a['home']} vs {a['away']}\n{b['label']}\n"
                   f"Cuota {b['odds']:.2f} · justa {1/b['fair']:.2f}\nStake {b['stake']:.1f}%\n\n"
                   f"<b>Datos que lo justifican</b>\n{justif(a, b)}")
            tg(msg); sent += 1
            st.setdefault("log", []).append({"ts": now, "match": f"{a['home']} vs {a['away']}",
                                             "bet": b["label"], "odds": b["odds"],
                                             "edge": round(b["edge"], 4), "stake": round(b["stake"], 2)})
        if sent >= cfg["max_alerts"]: break
    print("enviadas", sent)

def cmd_analiza(cfg, st, text):
    name = text.replace("/analiza", "").strip()
    if len(name) < 3: tg("Uso: /analiza equipo"); return
    matches = st.get("matches") or fetch_results()
    rk = ratings(build_stats(matches), cfg)
    if not rk: tg("Sin datos suficientes."); return
    team = match_team(name, rk["teams"], cfg.get("aliases", {}))
    if not team: tg(f"No encuentro a «{name}»."); return
    r = requests.get(f"{API}/sports/{cfg['league']}/odds/?apiKey={ODDS_KEY}"
                     f"&regions={cfg['region']}&markets={cfg['market']}&oddsFormat=decimal", timeout=30)
    if r.status_code != 200: tg(f"Error {r.status_code}"); return
    for ev in r.json():
        if team not in (ev["home_team"], ev["away_team"]): continue
        a = analyze_event(ev, rk, cfg)
        if not a: continue
        head = f"<b>{a['home']} vs {a['away']}</b>\n"
        if not a["bets"]: tg(head + "\nSin valor sobre el umbral."); return
        body = "\n\n".join(f"<b>{b['label']} @ {b['odds']:.2f}</b> · {b['edge']*100:+.1f}% · stake {b['stake']:.1f}%\n{justif(a, b)}" for b in a["bets"][:4])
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
            elif t.startswith("/hoy"): tg("Analizando..."); run_scan(cfg, st)
            elif t.startswith("/start"): tg("Comandos:\n/hoy - escanea\n/analiza equipo - analiza")
    except Exception as e: print("poll", e)

def main():
    cfg = load(CONFIG, None)
    if not cfg: print("sin config"); return
    st = load(STATE, {})
    poll(cfg, st)
    now = datetime.now(timezone.utc)
    if now.hour in cfg["scan_hours"] and now.minute < 30: run_scan(cfg, st)
    save(st)

if __name__ == "__main__":
    main()
