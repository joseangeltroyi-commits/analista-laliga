import os, json, time, math, difflib, sys
from datetime import datetime, timezone
import requests

ODDS_KEY = os.environ["ODDS_API_KEY"]
FD_KEY = os.environ["FOOTBALL_DATA_KEY"]
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
TG_CHAT = os.environ["TELEGRAM_CHAT_ID"]
API = "https://api.the-odds-api.com/v4"
FD = "https://api.football-data.org/v4"
STATE = "state.json"
CONFIG = "config.json"
N = 9
H1 = 0.44

def load(p, d):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return d

def save(s):
    with open(STATE, "w") as f:
        json.dump(s, f)

def tg(text):
    try:
        url = "https://api.telegram.org/bot" + TG_TOKEN + "/sendMessage"
        requests.post(url, data={"chat_id": TG_CHAT, "text": text,
                                 "parse_mode": "HTML",
                                 "disable_web_page_preview": True}, timeout=15)
    except Exception as e:
        print("tg", e, file=sys.stderr)

def norm(s):
    s = s.lower().replace(".", "").replace(",", "")
    for w in ("de ", "del ", "cf ", "fc ", "ud ", "cd "):
        s = s.replace(w, "")
    return s.strip()

def match_team(name, teams, aliases):
    n = norm(name)
    if n in aliases:
        c = norm(aliases[n])
        for t in teams:
            if norm(t) == c:
                return t
    best, sc = None, 0.0
    for t in teams:
        r = difflib.SequenceMatcher(None, n, norm(t)).ratio()
        if r > sc:
            best, sc = t, r
    if sc >= 0.72:
        return best
    return None

def pois(k, lam):
    return math.exp(-lam) * lam**k / math.factorial(k)

def fetch_results():
    urls = [FD + "/competitions/PD/matches?season=2026",
            FD + "/competitions/PD/matches"]
    for url in urls:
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
        if m.get("status") != "FINISHED":
            continue
        s = m.get("score", {}).get("fullTime", {})
        h, a = s.get("home"), s.get("away")
        if h is None or a is None:
            continue
        ht = m["homeTeam"]["name"]
        at = m["awayTeam"]["name"]
        for t in (ht, at):
            st.setdefault(t, {"hf": 0, "ha": 0, "hn": 0,
                              "af": 0, "aa": 0, "an": 0})
        st[ht]["hf"] += h
        st[ht]["ha"] += a
        st[ht]["hn"] += 1
        st[at]["af"] += a
        st[at]["aa"] += h
        st[at]["an"] += 1
    return st

def ratings(st, cfg):
    teams = [t for t, d in st.items()
             if d["hn"] + d["an"] >= cfg["min_matches"]]
    if not teams:
        return None
    th = sum(d["hn"] for d in st.values())
    ta = sum(d["an"] for d in st.values())
    lh = sum(d["hf"] for d in st.values()) / max(th, 1)
    la = sum(d["af"] for d in st.values()) / max(ta, 1)
    if lh <= 0 or la <= 0:
        return None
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
                  "aa": 1 + (aa - 1) * k, "da": 1 + (da - 1) * k,
                  "gf_h": d["hf"], "ga_h": d["ha"], "n_h": d["hn"],
                  "gf_a": d["af"], "ga_a": d["aa"], "n_a": d["an"]}
    return {"lh": lh, "la": la, "teams": out}

def matrix(lh, la):
    return [[pois(i, lh) * pois(j, la) for j in range(N + 1)]
            for i in range(N + 1)]

def fair(odds):
    inv = [1 / o for o in odds]
    s = sum(inv)
    return [i / s for i in inv]

def kelly(p, o, cfg):
    f = (p * o - 1) / (o - 1) if o > 1 else 0
    f = max(0.0, f) * cfg["kelly_fraction"]
    return min(f * 100, cfg["max_stake_pct"])

def med(v):
    v = sorted(v)
    return v[len(v) // 2]

def split_line(L):
    if abs(L * 2 - round(L * 2)) > 1e-9:
        return [L - 0.25, L + 0.25]
    return [L]

def ah_win_push(m, L, home=True):
    w = 0.0
    p = 0.0
    parts = split_line(L)
    for l in parts:
        for i, row in enumerate(m):
            for j, pr in enumerate(row):
                marg = (i - j) + l if home else (j - i) - l
                if marg > 1e-9:
                    w += pr
                elif abs(marg) <= 1e-9:
                    p += pr
    n = len(parts)
    return w / n, p / n

def totals_win_push(m, L, over=True):
    w = 0.0
    p = 0.0
    parts = split_line(L)
    for l in parts:
        for i in range(N + 1):
            for j in range(N + 1):
                t = i + j
                if over:
                    if t > l:
                        w += m[i][j]
                    elif abs(t - l) <= 1e-9:
                        p += m[i][j]
                else:
                    if t < l:
                        w += m[i][j]
                    elif abs(t - l) <= 1e-9:
                        p += m[i][j]
    n = len(parts)
    return w / n, p / n

def collect(ev):
    lines = {}
    for bm in ev.get("bookmakers", []):
        for mk in bm.get("markets", []):
            for o in mk.get("outcomes", []):
                key = (mk["key"], o.get("point"), o["name"])
                lines.setdefault(key, []).append(o["price"])
    return lines

def result_probs(m):
    H = 0.0
    D = 0.0
    A = 0.0
    for i in range(N + 1):
        for j in range(N + 1):
            if i > j:
                H += m[i][j]
            elif i == j:
                D += m[i][j]
            else:
                A += m[i][j]
    return H, D, A

def candidates(m, mh, ev, cfg, lines):
    out = []
    hh = ev["home_team"]
    aa = ev["away_team"]

    def add(key, label, nm, pt, prices, model):
        if not prices:
            return
        if len(prices) < cfg["min_books"]:
            return
        o = med(prices)
        if o < cfg["odds_min"] or o > cfg["odds_max"]:
            return
        out.append({"key": key, "label": label, "nm": nm, "pt": pt,
                    "odds": o, "model": model, "books": len(prices)})

    H, D, A = result_probs(m)

    p1 = lines.get(("h2h", None, "Home"))
    p2 = lines.get(("h2h", None, "Draw"))
    p3 = lines.get(("h2h", None, "Away"))
    if p1 and p2 and p3:
        add("h2h", "Gana " + hh, "Home", None, p1, H)
        add("h2h", "Empate", "Draw", None, p2, D)
        add("h2h", "Gana " + aa, "Away", None, p3, A)

    d1 = lines.get(("draw_no_bet", None, "Home"))
    d2 = lines.get(("draw_no_bet", None, "Away"))
    if d1 and d2:
        s = (H + A) or 1
        add("draw_no_bet", "Gana " + hh + " sin empate", "Home", None, d1, H / s)
        add("draw_no_bet", "Gana " + aa + " sin empate", "Away", None, d2, A / s)

    b1 = lines.get(("btts", None, "Yes"))
    b2 = lines.get(("btts", None, "No"))
    if b1 and b2:
        ph = 1 - sum(m[0])
        pa = 1 - sum(row[0] for row in m)
        add("btts", "Ambos marcan: si", "Yes", None, b1, ph * pa)
        add("btts", "Ambos marcan: no", "No", None, b2, 1 - ph * pa)

    for (mk, pt, nm), pr in lines.items():
        if pt is None:
            continue
        if mk == "totals" and nm in ("Over", "Under"):
            w, p = totals_win_push(m, pt, nm == "Over")
            if nm == "Over":
                add("totals", "Mas de " + str(pt), nm, pt, pr, w + p / med(pr))
            else:
                add("totals", "Menos de " + str(pt), nm, pt, pr, w + p / med(pr))
        if mk == "spreads" and nm in ("Home", "Away"):
            w, p = ah_win_push(m, pt, nm == "Home")
            who = hh if nm == "Home" else aa
            lbl = "Handicap " + str(pt) + " " + who
            add("spreads", lbl, nm, pt, pr, w + p / med(pr))

    for (mk, pt, nm), pr in lines.items():
        if mk != "correct_score":
            continue
        try:
            i, j = [int(x) for x in nm.replace("-", ":").split(":")]
        except Exception:
            continue
        if i <= N and j <= N:
            add("correct_score", "Resultado " + str(i) + ":" + str(j),
                nm, None, pr, m[i][j])

    if mh:
        Hh, Dh, Ah = result_probs(mh)
        q1 = lines.get(("h2h_h1", None, "Home"))
        q2 = lines.get(("h2h_h1", None, "Draw"))
        q3 = lines.get(("h2h_h1", None, "Away"))
        if q1 and q2 and q3:
            add("h2h_h1", "Gana " + hh + " al descanso", "Home", None, q1, Hh)
            add("h2h_h1", "Empate al descanso", "Draw", None, q2, Dh)
            add("h2h_h1", "Gana " + aa + " al descanso", "Away", None, q3, Ah)
        r1 = lines.get(("btts_h1", None, "Yes"))
        r2 = lines.get(("btts_h1", None, "No"))
        if r1 and r2:
            ph = 1 - sum(mh[0])
            pa = 1 - sum(row[0] for row in mh)
            add("btts_h1", "Ambos marcan al descanso: si", "Yes", None, r1, ph * pa)
            add("btts_h1", "Ambos marcan al descanso: no", "No", None, r2, 1 - ph * pa)
        for (mk, pt, nm), pr in lines.items():
            if mk != "totals_h1" or pt is None:
                continue
            if nm not in ("Over", "Under"):
                continue
            w, p = totals_win_push(mh, pt, nm == "Over")
            if nm == "Over":
                add("totals_h1", "Mas de " + str(pt) + " al descanso",
                    nm, pt, pr, w + p / med(pr))
            else:
                add("totals_h1", "Menos de " + str(pt) + " al descanso",
                    nm, pt, pr, w + p / med(pr))
    return out

def analyze_event(ev, r, cfg):
    home = match_team(ev["home_team"], r["teams"], cfg.get("aliases", {}))
    away = match_team(ev["away_team"], r["teams"], cfg.get("aliases", {}))
    if not home or not away:
        return None
    hh = r["teams"][home]
    aa = r["teams"][away]
    lh = r["lh"] * hh["ah"] * aa["da"]
    la = r["la"] * aa["aa"] * hh["dh"]
    m = matrix(lh, la)
    mh = matrix(lh * H1, la * H1)
    lines = collect(ev)

    pairs = {}
    for (k, pt, nm), pr in lines.items():
        pairs.setdefault((k, pt), {})[nm] = pr

    bets = []
    for c in candidates(m, mh, ev, cfg, lines):
        group = pairs.get((c["key"], c["pt"]), {})
        names = list(group.keys())
        if len(names) < 2 or c["nm"] not in names:
            continue
        fp = fair([med(group[x]) for x in names])[names.index(c["nm"])]
        edge = c["model"] - fp
        if edge >= cfg["edge_min"]:
            bets.append({**c, "fair": fp, "edge": edge,
                         "stake": kelly(c["model"], c["odds"], cfg)})
    bets.sort(key=lambda x: -x["edge"])
    return {"home": home, "away": away, "lh": lh, "la": la,
            "lg": (r["lh"], r["la"]), "hh": hh, "aa": aa, "bets": bets}

def justif(a, b):
    hn = max(a["hh"]["n_h"], 1)
    an = max(a["aa"]["n_a"], 1)
    rows = []
    rows.append("Casa: %.2f a favor / %.2f en contra en %d partidos"
                % (a["hh"]["gf_h"] / hn, a["hh"]["ga_h"] / hn, a["hh"]["n_h"]))
    rows.append("Fuera: %.2f a favor / %.2f en contra en %d partidos"
                % (a["aa"]["gf_a"] / an, a["aa"]["ga_a"] / an, a["aa"]["n_a"]))
    rows.append("Media de la liga: %.2f / %.2f" % (a["lg"][0], a["lg"][1]))
    rows.append("Goles esperados del modelo: %.2f - %.2f" % (a["lh"], a["la"]))
    rows.append("Probabilidad modelo %d%% contra mercado %d%%"
                % (b["model"] * 100, b["fair"] * 100))
    rows.append("Cuotas de %d casas" % b["books"])
    return "\n".join(rows)

def run_scan(cfg, st):
    url = (API + "/sports/" + cfg["league"] + "/odds/?apiKey=" + ODDS_KEY
           + "&regions=" + cfg["region"] + "&markets=" + cfg["market"]
           + "&oddsFormat=decimal")
    r = requests.get(url, timeout=30)
    print("http", r.status_code, "creditos:", r.headers.get("x-requests-remaining", "?"))
    if r.status_code != 200:
        return
    events = r.json()
    print("eventos", len(events))
    matches = st.get("matches") or fetch_results()
    st["matches"] = matches
    rk = ratings(build_stats(matches), cfg)
    if not rk:
        print("sin datos suficientes")
        return
    print("equipos con datos", len(rk["teams"]))
    lo, hi = cfg["window_h"]
    now = time.time()
    sent = 0
    for ev in events:
        ct = ev["commence_time"].replace("Z", "+00:00")
        h = (datetime.fromisoformat(ct).timestamp() - now) / 3600
        if h < lo or h > hi:
            continue
        a = analyze_event(ev, rk, cfg)
        if not a or not a["bets"]:
            continue
        b = a["bets"][0]
        msg = ("<b>VALOR %+.1f%%</b>\n\n" % (b["edge"] * 100))
        msg += a["home"] + " vs " + a["away"] + "\n"
        msg += b["label"] + "\n"
        msg += "Cuota %.2f / justa %.2f\n" % (b["odds"], 1 / b["fair"])
        msg += "Stake %.1f%%\n\n" % b["stake"]
        msg += "<b>Datos que lo justifican</b>\n" + justif(a, b)
        tg(msg)
        sent += 1
        st.setdefault("log", []).append({
            "ts": now, "match": a["home"] + " vs " + a["away"],
            "bet": b["label"], "odds": b["odds"],
            "edge": round(b["edge"], 4), "stake": round(b["stake"], 2)})
        if sent >= cfg["max_alerts"]:
            break
    print("enviadas", sent)

def cmd_analiza(cfg, st, text):
    name = text.replace("/analiza", "").strip()
    if len(name) < 3:
        tg("Uso: /analiza equipo")
        return
    matches = st.get("matches") or fetch_results()
    rk = ratings(build_stats(matches), cfg)
    if not rk:
        tg("Sin datos suficientes.")
        return
    team = match_team(name, rk["teams"], cfg.get("aliases", {}))
    if not team:
        tg("No encuentro a " + name)
        return
    url = (API + "/sports/" + cfg["league"] + "/odds/?apiKey=" + ODDS_KEY
           + "&regions=" + cfg["region"] + "&markets=" + cfg["market"]
           + "&oddsFormat=decimal")
    r = requests.get(url, timeout=30)
    if r.status_code != 200:
        tg("Error " + str(r.status_code))
        return
    for ev in r.json():
        if team not in (ev["home_team"], ev["away_team"]):
            continue
        a = analyze_event(ev, rk, cfg)
        if not a:
            continue
        head = "<b>" + a["home"] + " vs " + a["away"] + "</b>\n"
        if not a["bets"]:
            tg(head + "\nSin valor sobre el umbral.")
            return
        chunks = []
        for b in a["bets"][:4]:
            chunks.append("<b>" + b["label"] + " @ %.2f</b> · %+.1f%% · stake %.1f%%\n%s"
                          % (b["odds"], b["edge"] * 100, b["stake"], justif(a, b)))
        tg(head + "\n" + "\n\n".join(chunks))
        return
    tg("Sin partido proximo para " + team)

def poll(cfg, st):
    off = st.get("offset", 0)
    try:
        url = ("https://api.telegram.org/bot" + TG_TOKEN
               + "/getUpdates?offset=" + str(off + 1) + "&timeout=0")
        r = requests.get(url, timeout=20)
        for u in r.json().get("result", []):
            st["offset"] = u["update_id"]
            m = u.get("message", {})
            chat = str(m.get("chat", {}).get("id"))
            if chat != str(TG_CHAT):
                continue
            t = m.get("text", "")
            if t.startswith("/analiza"):
                cmd_analiza(cfg, st, t)
            elif t.startswith("/hoy"):
                tg("Analizando...")
                run_scan(cfg, st)
            elif t.startswith("/start"):
                tg("Comandos:\n/hoy - escanea\n/analiza equipo - analiza")
    except Exception as e:
        print("poll", e)

def main():
    cfg = load(CONFIG, None)
    if not cfg:
        print("sin config")
        return
    st = load(STATE, {})
    print("inicio", datetime.now(timezone.utc).isoformat())
    poll(cfg, st)
    now = datetime.now(timezone.utc)
    forzado = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if forzado or (now.hour in cfg["scan_hours"] and now.minute < 30):
        run_scan(cfg, st)
    save(st)

if __name__ == "__main__":
    main()
