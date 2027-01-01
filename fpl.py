# FPL AI asistent - faza 1
# Stiahne data z oficialneho FPL API, spocita ocakavane body (xPts)
# a ulozi odporucania do data.json, ktory zobrazuje index.html.

import json, math, os, urllib.request, datetime

TEAM_ID = int(os.environ.get("FPL_TEAM_ID", "1168956"))
# Adamove rozhodnutia (napr. v ktorom kole zahrá Free Hit) – nastavenia.json
try:
    with open("nastavenia.json", encoding="utf-8") as _fh:
        NASTAVENIA = json.load(_fh)
except FileNotFoundError:
    NASTAVENIA = {}
HORIZON = 5          # na kolko kol dopredu planujeme transfery
API = "https://fantasy.premierleague.com/api/"
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
GOAL_PTS = {1: 10, 2: 6, 3: 5, 4: 4}
CS_PTS = {1: 4, 2: 4, 3: 1, 4: 0}
DEFCON_THR = {1: 99, 2: 10, 3: 12, 4: 12}


def get(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0 fpl-asistent"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def poisson_at_least(lam, k):
    # pravdepodobnost, ze nastane aspon k udalosti
    return 1 - sum(math.exp(-lam) * lam ** i / math.factorial(i) for i in range(k))


# ---------- kurzy stávkových kancelárií (The Odds API) ----------
ODDS_FILE = "odds.json"
ODDS_MAX_AGE_H = 6          # kurzy sťahujeme najviac raz za 6 h (bezplatný program má 500 požiadaviek mesačne)
ODDS_WEIGHT = 0.7           # koľko váhy majú kurzy oproti modelu z výsledkov
# FPL názov tímu → slová, ktoré má názov v kurzoch
ALIAS = {"Man City": "manchester city", "Man Utd": "manchester united", "Spurs": "tottenham", "Nott'm Forest": "nottingham",
         "Brighton": "brighton", "Wolves": "wolverhampton", "Newcastle": "newcastle", "Leeds": "leeds", "West Ham": "west ham",
         "Sheffield Utd": "sheffield", "Hull City": "hull", "Coventry City": "coventry", "Ipswich Town": "ipswich"}


def odds_fetch():
    """Vráti zoznam zápasov s kurzami. Sťahuje len ak je kľúč a uložené kurzy sú staršie ako ODDS_MAX_AGE_H."""
    key = os.environ.get("ODDS_API_KEY", "").strip()
    cached = None
    if os.path.exists(ODDS_FILE):
        with open(ODDS_FILE, encoding="utf-8") as fh:
            cached = json.load(fh)
        age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(cached["stiahnute"])).total_seconds() / 3600
        if age < ODDS_MAX_AGE_H or not key:
            return cached
    if not key:
        return None
    url = ("https://api.the-odds-api.com/v4/sports/soccer_epl/odds/?regions=uk&markets=h2h,totals&oddsFormat=decimal&apiKey=" + key)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "fpl-asistent"})
        with urllib.request.urlopen(req, timeout=30) as r:
            events = json.loads(r.read().decode())
            left = r.headers.get("x-requests-remaining")
    except Exception as e:                       # kľúč neplatný, limit vyčerpaný a pod.: použijeme staré kurzy
        print("Kurzy sa nepodarilo stiahnuť:", e)
        return cached
    data = {"stiahnute": datetime.datetime.now(datetime.timezone.utc).isoformat(), "zostava_poziadaviek": left, "zapasy": events}
    with open(ODDS_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    return data


def poisson_probs(lh, la, n=10):
    ph = [math.exp(-lh) * lh ** i / math.factorial(i) for i in range(n)]
    pa = [math.exp(-la) * la ** i / math.factorial(i) for i in range(n)]
    H = D = A = U = 0.0
    for i in range(n):
        for j in range(n):
            q = ph[i] * pa[j]
            if i > j: H += q
            elif i == j: D += q
            else: A += q
            if i + j <= 2: U += q
    return H, D, A, 1 - U


def fit_lambdas(pH, pD, pA, pO):
    """Nájde očakávané góly domácich a hostí, ktoré najlepšie sedia na pravdepodobnosti z kurzov."""
    def err(lh, la):
        H, D, A, O = poisson_probs(lh, la)
        e = (H - pH) ** 2 + (D - pD) ** 2 + (A - pA) ** 2
        if pO is not None:
            e += (O - pO) ** 2
        return e
    best = min(((err(h / 10, a / 10), h / 10, a / 10) for h in range(2, 40) for a in range(2, 40)))
    _, bh, ba = best
    best = min(((err(bh + i / 100, ba + j / 100), bh + i / 100, ba + j / 100) for i in range(-10, 11) for j in range(-10, 11)
                if bh + i / 100 > 0.05 and ba + j / 100 > 0.05))
    return best[1], best[2]


def odds_lambdas(odds, teams):
    """Pre každý zápas s kurzami vráti {(domáci_id, hostia_id): (λ domácich, λ hostí, pH, pD, pA)}."""
    if not odds:
        return {}
    def tid(name):
        n = name.lower()
        for t in teams.values():
            key = ALIAS.get(t["name"], t["name"].lower())
            if key in n:
                return t["id"]
        return None
    out = {}
    for ev in odds.get("zapasy", []):
        h, a = tid(ev.get("home_team", "")), tid(ev.get("away_team", ""))
        if not h or not a:
            continue
        ps, overs = [], []
        for bk in ev.get("bookmakers", []):
            for mk in bk.get("markets", []):
                if mk["key"] == "h2h":
                    pr = {o["name"]: 1 / o["price"] for o in mk["outcomes"] if o.get("price")}
                    if len(pr) == 3:
                        tot = sum(pr.values())        # odstránime maržu kancelárie
                        ps.append((pr.get(ev["home_team"], 0) / tot, pr.get("Draw", 0) / tot, pr.get(ev["away_team"], 0) / tot))
                elif mk["key"] == "totals":
                    o = {x["name"]: 1 / x["price"] for x in mk["outcomes"] if x.get("point") == 2.5 and x.get("price")}
                    if "Over" in o and "Under" in o:
                        overs.append(o["Over"] / (o["Over"] + o["Under"]))
        if not ps:
            continue
        pH = sum(x[0] for x in ps) / len(ps); pD = sum(x[1] for x in ps) / len(ps); pA = sum(x[2] for x in ps) / len(ps)
        pO = sum(overs) / len(overs) if overs else None
        lh, la = fit_lambdas(pH, pD, pA, pO)
        out[(h, a)] = (lh, la, pH, pD, pA)
    return out


def main():
    boot = get("bootstrap-static/")
    fixtures = get("fixtures/")
    events = boot["events"]
    teams = {t["id"]: t for t in boot["teams"]}
    players = boot["elements"]

    nxt = next((e for e in events if e.get("is_next")), None)
    cur = next((e for e in events if e.get("is_current")), None)
    if nxt is None:
        raise SystemExit("Sezona skoncila - ziadne dalsie kolo.")
    next_gw = nxt["id"]
    gws = list(range(next_gw, min(next_gw + HORIZON, 39)))

    # odohrane zapasy kazdeho timu (na odhad, ako casto hrac nastupuje)
    played = {tid: 0 for tid in teams}
    for fx in fixtures:
        if fx.get("finished"):
            played[fx["team_h"]] += 1
            played[fx["team_a"]] += 1

    # buduce zapasy podla kola
    fx_by_gw = {gw: [] for gw in gws}
    for fx in fixtures:
        if fx.get("event") in fx_by_gw:
            fx_by_gw[fx["event"]].append(fx)

    def team_fixtures(tid, gw):
        out = []
        for fx in fx_by_gw.get(gw, []):
            if fx["team_h"] == tid:
                out.append((fx["team_a"], True, fx.get("team_h_difficulty")))
            elif fx["team_a"] == tid:
                out.append((fx["team_h"], False, fx.get("team_a_difficulty")))
        return out

    # sila timov zo skutocnych vysledkov (FPL od 2026/27 posiela strength_attack/defence = 0)
    # goly strelene/inkasovane na zapas, priblizene k ligovemu priemeru (K "virtualnych" priemernych zapasov)
    K = 6
    gf = {tid: 0.0 for tid in teams}; ga = {tid: 0.0 for tid in teams}
    for fx in fixtures:
        if fx.get("finished") and fx.get("team_h_score") is not None:
            h, a = fx["team_h"], fx["team_a"]
            gf[h] += fx["team_h_score"]; ga[h] += fx["team_a_score"]
            gf[a] += fx["team_a_score"]; ga[a] += fx["team_h_score"]
    tot_g = sum(gf.values()); tot_m = sum(played.values())
    avg = tot_g / tot_m if tot_m else 1.35
    att = {t: (gf[t] + K * avg) / (played[t] + K) / avg for t in teams}   # 1.0 = priemer, viac = lepsi utok
    leak = {t: (ga[t] + K * avg) / (played[t] + K) / avg for t in teams}  # 1.0 = priemer, viac = horsia obrana

    odds = odds_fetch()
    OL = odds_lambdas(odds, teams)

    def match_lambdas(home_id, away_id):
        """Očakávané góly (domáci, hostia): model z výsledkov, zmiešaný s kurzami, ak sú."""
        mh = avg * att[home_id] * leak[away_id] * 1.08
        ma = avg * att[away_id] * leak[home_id] * 0.92
        if (home_id, away_id) in OL:
            lh, la = OL[(home_id, away_id)][:2]
            return ODDS_WEIGHT * lh + (1 - ODDS_WEIGHT) * mh, ODDS_WEIGHT * la + (1 - ODDS_WEIGHT) * ma, True
        return mh, ma, False

    # AI odhady šance, že hráč nastúpi (ai.json z ai_spravy.py), platia pre najbližšie kolo
    AI = {}
    if os.path.exists("ai.json"):
        with open("ai.json", encoding="utf-8") as fh:
            ai_raw = json.load(fh)
        if ai_raw.get("kolo") == next_gw:
            AI = {h["id"]: h for h in ai_raw.get("hraci", [])}
    else:
        ai_raw = None

    def player_xpts(p, gw, first_gw):
        pos = p["element_type"]
        tid = p["team"]
        # 1) sanca, ze nastupi
        status = p.get("status")
        chance = p.get("chance_of_playing_next_round") if first_gw else p.get("chance_of_playing_this_round")
        if chance is None:
            avail = 1.0 if status == "a" else (0.0 if status in ("u", "n", "s", "i") and first_gw else 0.75)
        else:
            avail = f(chance) / 100
        if not first_gw and status in ("i", "s") and p.get("chance_of_playing_next_round") is None:
            avail = 0.5  # dlhsie zranenie - neskorsie kola s otaznikom
        ai_h = AI.get(p["id"])
        if ai_h and first_gw:
            # AI odhad je šanca na 60+ minút; podiel štartov nižšie by ho započítal druhýkrát, preto ho tu vydelíme
            gp_ = max(played.get(tid, 1), 1)
            ps_ = min(1.0, f(p.get("starts")) / gp_) if gp_ else 0
            avail = min(1.0, (ai_h["sanca_nastupu"] / 100) / max(ps_ * 0.92, 0.25))
        gp = max(played.get(tid, 1), 1)
        starts = f(p.get("starts"))
        mins = f(p.get("minutes"))
        p_start = min(1.0, starts / gp) if gp else 0
        if mins < 90:
            p_start = min(p_start, 0.3)
        p60 = avail * p_start * 0.92
        p_play = avail * min(1.0, p_start + 0.15)
        if p_play <= 0:
            return 0.0

        per90 = 90 / mins if mins > 0 else 0
        xg90 = f(p.get("expected_goals_per_90")) or f(p.get("expected_goals")) * per90
        xa90 = f(p.get("expected_assists_per_90")) or f(p.get("expected_assists")) * per90
        bonus90 = f(p.get("bonus")) * per90
        saves90 = f(p.get("saves")) * per90
        dc90 = f(p.get("defensive_contribution_per_90")) or f(p.get("defensive_contribution")) * per90

        total = 0.0
        for opp, home, _diff in team_fixtures(tid, gw):
            lh, la, _ = match_lambdas(tid, opp) if home else match_lambdas(opp, tid)
            lam_for, lam_against = (lh, la) if home else (la, lh)
            atk_f = lam_for / avg                           # ocakavane goly timu vs. priemer (domace prostredie uz zapocitane)
            pts = 2 * p60 + 1 * (p_play - p60)              # body za odohrane minuty
            pts += p60 * GOAL_PTS[pos] * xg90 * atk_f       # goly
            pts += p60 * 3 * xa90 * atk_f                   # asistencie
            cs = math.exp(-lam_against)
            pts += p60 * CS_PTS[pos] * cs                   # ciste konto
            if pos in (1, 2):
                pts -= p60 * 0.5 * lam_against * 0.9        # inkasovane goly
            if pos == 1:
                pts += p60 * saves90 / 3                    # zakroky
            elif dc90 > 0:
                pts += p60 * 2 * poisson_at_least(dc90, DEFCON_THR[pos])  # DefCon
            pts += p60 * min(bonus90, 1.5) * atk_f ** 0.5  # bonus
            total += pts
        # mierne prihliadnutie na aktualnu formu
        return 0.8 * total + 0.2 * f(p.get("form")) * len(team_fixtures(tid, gw)) * avail

    for p in players:
        p["xp"] = [round(player_xpts(p, gw, i == 0), 2) for i, gw in enumerate(gws)]
        p["xp1"] = p["xp"][0] if p["xp"] else 0
        p["xpH"] = round(sum(p["xp"]), 2)

    by_id = {p["id"]: p for p in players}

    def card(p):
        nextopp, fx = [], []
        for i, gw in enumerate(gws):
            for opp, home, diff in team_fixtures(p["team"], gw):
                if i < 3:
                    nextopp.append(f"{teams[opp]['short_name']}{'(D)' if home else '(V)'}")
                fx.append({"kolo": gw, "super": teams[opp]["short_name"], "doma": home, "fdr": diff or 3})
        return {
            "id": p["id"], "meno": p["web_name"], "tim": teams[p["team"]]["short_name"],
            "poz": POS[p["element_type"]], "cena": p["now_cost"] / 10, "predaj": p["sell"] / 10 if p.get("moj") else None,
            "xp1": p["xp1"], "xpH": p["xpH"], "forma": f(p.get("form")),
            "vlastnictvo": f(p.get("selected_by_percent")),
            "stav": p.get("status"), "sprava": p.get("news") or "",
            "zapasy": nextopp, "fx": fx, "xp": p["xp"],
            "meno_cele": f"{p.get('first_name','')} {p.get('second_name','')}".strip(),
            "body": p.get("total_points"), "goly": p.get("goals_scored"), "asist": p.get("assists"),
            "cs": p.get("clean_sheets"), "minuty": p.get("minutes"),
            "ai": ({"sanca": AI[p["id"]]["sanca_nastupu"], "dovod": AI[p["id"]]["dovod"], "zdroj": AI[p["id"]].get("zdroj", "")} if p["id"] in AI else None),
        }

    # tvoj tim (posledna zverejnena zostava)
    picks_gw = cur["id"] if cur else next_gw - 1
    entry = get(f"entry/{TEAM_ID}/")
    picks = get(f"entry/{TEAM_ID}/event/{picks_gw}/picks/")
    bank = picks["entry_history"]["bank"] / 10

    # chipy: ktore su pouzite a ktore este ostavaju (2 sady: kola 1-19 a 20-38)
    hist = get(f"entry/{TEAM_ID}/history/")
    used = hist.get("chips", [])
    CHIP_SK = {"wildcard": "Wildcard", "freehit": "Free Hit", "bboost": "Bench Boost", "3xc": "Triple Captain"}
    chips = []
    for c in boot.get("chips", []):
        u = next((x for x in used if x["name"] == c["name"] and c["start_event"] <= x["event"] <= c["stop_event"]), None)
        chips.append({"kod": c["name"], "nazov": CHIP_SK.get(c["name"], c["name"]), "od": c["start_event"], "do": c["stop_event"],
                      "pouzity": u["event"] if u else None})
    squad = [by_id[x["element"]] for x in picks["picks"]]

    # predajná cena: pri zdražení FPL vráti nákupnú cenu + polovicu zisku (zaokrúhlenú nadol), pri zlacnení dnešnú cenu.
    # Nákupná cena = posledný prestup dnu, inak cena zo začiatku sezóny. Prestupy vo Free Hite sú dočasné, preto sa nerátajú.
    fh_kola = {c["event"] for c in used if c["name"] == "freehit"}
    kupa = {}
    for t in sorted(get(f"entry/{TEAM_ID}/transfers/"), key=lambda t: t["time"]):
        if t["event"] not in fh_kola:
            kupa[t["element_in"]] = t["element_in_cost"]
    for p in players:
        p["sell"] = p["now_cost"]
    for p in squad:
        now = p["now_cost"]
        buy = kupa.get(p["id"], now - (p.get("cost_change_start") or 0))
        p["sell"] = buy + (now - buy) // 2 if now > buy else now
        p["moj"] = True

    # najlepsia zostava 11 z tvojich 15 pre najblizsie kolo
    def best_xi(sq, k=0):
        val = lambda p: p["xp"][k] if p["xp"] else 0
        best, best_sc = None, -1
        for d in range(3, 6):
            for m in range(2, 6):
                fw = 10 - d - m
                if fw < 1 or fw > 3:
                    continue
                need = {1: 1, 2: d, 3: m, 4: fw}
                xi = []
                ok = True
                for pos, n in need.items():
                    c = sorted([p for p in sq if p["element_type"] == pos], key=lambda p: -val(p))
                    if len(c) < n:
                        ok = False
                        break
                    xi += c[:n]
                if ok:
                    sc = sum(val(p) for p in xi)
                    if sc > best_sc:
                        best, best_sc = xi, sc
        return best, best_sc

    xi, xi_score = best_xi(squad)
    xi_ids = {p["id"] for p in xi}
    bench = sorted([p for p in squad if p["id"] not in xi_ids], key=lambda p: (p["element_type"] != 1, -p["xp1"]))
    caps = sorted(xi, key=lambda p: -p["xp1"])

    # ---------- voľné prestupy: prepočet histórie (+1 za kolo, max 5; kolo s Wildcard/Free Hit nič nemení) ----------
    chip_gw = {c["event"]: c["name"] for c in used}
    ft = 1
    for h in hist.get("current", []):
        g = h["event"]
        if g < 2:
            continue
        if chip_gw.get(g) in ("wildcard", "freehit"):
            continue
        ft = min(5, max(0, ft - h["event_transfers"]) + 1)
    free_tr = ft

    # najlepsie jednotlive transfery (horizont HORIZON kol)
    club_count = {}
    for p in squad:
        club_count[p["team"]] = club_count.get(p["team"], 0) + 1
    squad_ids = {p["id"] for p in squad}
    transfers = []
    for out in squad:
        budget = bank + out["sell"] / 10
        for cand in players:
            if cand["id"] in squad_ids or cand["element_type"] != out["element_type"]:
                continue
            if cand["now_cost"] / 10 > budget + 1e-9:
                continue
            if cand["team"] != out["team"] and club_count.get(cand["team"], 0) >= 3:
                continue
            if cand.get("status") != "a":
                continue
            gain = cand["xpH"] - out["xpH"]
            if gain > 0.5:
                transfers.append({"von": card(out), "dnu": card(cand), "zisk": round(gain, 2)})
    transfers.sort(key=lambda t: -t["zisk"])
    seen, top_tr = set(), []
    for t in transfers:
        key = t["dnu"]["id"]
        if key in seen:
            continue
        seen.add(key)
        top_tr.append(t)
        if len(top_tr) == 8:
            break

    # ---------- plánovač Free Hitu ----------
    # Pre každé kolo, v ktorom ešte môže byť Free Hit použitý, nájdi najlepšiu jedenástku na to jedno kolo
    # (rozpočet = hodnota tvojho tímu + banka, max 3 hráči z klubu, plus najlacnejšia lavička) a porovnaj s tvojou zostavou.
    squad_value = sum(p["sell"] for p in squad) / 10 + bank
    pool = [p for p in players if p.get("status") in ("a", "d") and p["xp"]]

    def free_hit_xi(k, val=None, ban=()):
        val = val or (lambda p: p["xp"][k])
        best = None
        for d in range(3, 6):
            for m in range(2, 6):
                fw = 10 - d - m
                if fw < 1 or fw > 3:
                    continue
                need = {1: 1, 2: d, 3: m, 4: fw}
                full = {1: 2, 2: 5, 3: 5, 4: 3}
                # lavička: najlacnejší hráči, ktorí doplnia kádr na 2/5/5/3
                cheap = {pos: sorted([p for p in players if p["element_type"] == pos and p.get("status") == "a"], key=lambda p: p["now_cost"]) for pos in POS}
                bench, bclubs = [], set()
                for pos in POS:
                    n = full[pos] - need[pos]
                    for p in cheap[pos]:
                        if n == 0:
                            break
                        if p["team"] in bclubs:
                            continue
                        bench.append(p); bclubs.add(p["team"]); n -= 1
                budget = squad_value - sum(p["sell"] for p in bench) / 10
                # štart: najlepší podľa bodov, potom lacnejšie výmeny s najmenšou stratou, kým sedí rozpočet a kluby
                bench_ids = {p["id"] for p in bench}
                cand = {pos: sorted([p for p in pool if p["element_type"] == pos and p["id"] not in bench_ids and p["id"] not in ban], key=lambda p: -val(p))[:60] for pos in POS}
                xi = []
                for pos, n in need.items():
                    xi += cand[pos][:n]
                def clubs_ok(team):
                    cnt = {}
                    for p in team + bench:
                        cnt[p["team"]] = cnt.get(p["team"], 0) + 1
                    return max(cnt.values()) <= 3
                def cost(team):
                    return sum(p["sell"] for p in team) / 10   # vlastný hráč, ktorý ostane, stojí len svoju predajnú cenu
                def club_counts(team):
                    cnt = {}
                    for p in team + bench:
                        cnt[p["team"]] = cnt.get(p["team"], 0) + 1
                    return cnt
                for _ in range(400):
                    over = cost(xi) - budget
                    cnt = club_counts(xi)
                    bad = {t for t, n in cnt.items() if n > 3}
                    if over <= 1e-9 and not bad:
                        break
                    ids = {p["id"] for p in xi}
                    best_sw, best_r = None, None
                    for i, a in enumerate(xi):
                        if bad and a["team"] not in bad:
                            continue                      # najprv oprav prekročený klub
                        for b in cand[a["element_type"]]:
                            if b["id"] in ids or (b["team"] != a["team"] and cnt.get(b["team"], 0) >= 3):
                                continue
                            if bad and b["team"] in bad:
                                continue
                            save = (a["sell"] - b["sell"]) / 10
                            loss = val(a) - val(b)
                            if bad:
                                if over - save > 1e-9 and save <= 0:
                                    continue
                                r = loss
                            else:
                                if save <= 0:
                                    continue
                                r = loss / save
                            if best_r is None or r < best_r:
                                best_sw, best_r = (i, b), r
                    if best_sw is None:
                        break
                    xi[best_sw[0]] = best_sw[1]
                if cost(xi) > budget + 1e-9 or not clubs_ok(xi):
                    if os.environ.get("FH_DEBUG"):
                        print("FH fail", k, d, m, fw, round(cost(xi), 1), round(budget, 1), clubs_ok(xi))
                    continue
                # vylepšenia: výmena za lepšieho hráča, ak to rozpočet a kluby dovolia
                while True:
                    best_up = None
                    ids = {p["id"] for p in xi}
                    for i, a in enumerate(xi):
                        for b in cand[a["element_type"]]:
                            g = val(b) - val(a)
                            if b["id"] in ids or g <= 0.05 or (best_up and g <= best_up[0]):
                                continue
                            trial = xi[:i] + [b] + xi[i + 1:]
                            if cost(trial) <= budget + 1e-9 and clubs_ok(trial):
                                best_up = (g, trial)
                    if not best_up:
                        break
                    xi = best_up[1]
                sc = sum(val(p) for p in xi) + max(val(p) for p in xi)   # + kapitán
                if best is None or sc > best[0]:
                    best = (sc, xi, bench, cost(xi) + cost(bench))
        return best

    fh = None
    fh_chip = next((c for c in chips if c["kod"] == "freehit" and c["od"] <= next_gw <= c["do"] and not c["pouzity"]), None)
    if fh_chip:
        fh = {"do": fh_chip["do"], "rozpocet": round(squad_value, 1), "kola": []}
        for k, gw in enumerate(gws):
            if gw > fh_chip["do"]:
                break
            res = free_hit_xi(k)
            if not res:
                continue
            sc, fxi, fbench, fcost = res
            own_xi, own_sc = best_xi(squad, k)
            own_total = own_sc + max(p["xp"][k] for p in own_xi)
            cap = max(fxi, key=lambda p: p["xp"][k])
            fh["kola"].append({
                "kolo": gw, "free_hit": round(sc, 1), "tvoja": round(own_total, 1), "zisk": round(sc - own_total, 1),
                "kapitan": cap["id"], "cena": round(fcost, 1),
                "zostava": [dict(card(p), xk=p["xp"][k]) for p in sorted(fxi, key=lambda p: p["element_type"])],
                "lavicka": [card(p) for p in fbench],
                "zapasov": sum(len(team_fixtures(t, gw)) for t in teams) // 2,
            })
            # druhá zostava: iní hráči (menej obľúbení majú prednosť), z prvej ostanú nanajvýš traja najlepší
            keep = {p["id"] for p in sorted(fxi, key=lambda p: -p["xp"][k])[:3]}
            res2 = free_hit_xi(k, val=lambda p: p["xp"][k] * (1 - 0.15 * f(p.get("selected_by_percent")) / 100),
                               ban={p["id"] for p in fxi} - keep)
            if res2:
                _, xi2, bench2, cost2 = res2
                cap2 = max(xi2, key=lambda p: p["xp"][k])
                fh["kola"][-1]["b"] = {
                    "free_hit": round(sum(p["xp"][k] for p in xi2) + cap2["xp"][k], 1), "kapitan": cap2["id"], "cena": round(cost2, 1),
                    "zostava": [dict(card(p), xk=p["xp"][k]) for p in sorted(xi2, key=lambda p: p["element_type"])],
                    "lavicka": [card(p) for p in bench2]}
        # zásobník hráčov na ručné modelovanie: top 30 na post pre každé kolo Free Hitu
        pool_ids = set()
        for k, gw in enumerate(gws):
            if gw > fh_chip["do"]:
                break
            for pos in POS:
                c = sorted([p for p in pool if p["element_type"] == pos], key=lambda p: -p["xp"][k])[:30]
                pool_ids.update(p["id"] for p in c)
        for r in fh["kola"]:
            pool_ids.update(p["id"] for p in r["zostava"] + r["lavicka"])
            if r.get("b"):
                pool_ids.update(p["id"] for p in r["b"]["zostava"] + r["b"]["lavicka"])
        pool_ids.update(p["id"] for p in squad)
        cheapest = {pos: sorted([p for p in players if p["element_type"] == pos and p.get("status") == "a"], key=lambda p: p["now_cost"])[:6] for pos in POS}
        for c in cheapest.values():
            pool_ids.update(p["id"] for p in c)
        fh["pool"] = [card(by_id[i]) for i in sorted(pool_ids)]
        if fh["kola"]:
            fh["odporucane"] = max(fh["kola"], key=lambda r: r["zisk"])["kolo"]

    # ---------- najlepšia zostava na každé kolo: z tvojich 15 hráčov a z celej ligy ----------
    kola, kola_ids = [], set()
    def zostava_kola(xi_, bench_, k):
        val = lambda p: p["xp"][k]
        order = sorted(xi_, key=lambda p: -val(p))
        lav = sorted(bench_, key=lambda p: (p["element_type"] != 1, -val(p)))
        kola_ids.update(p["id"] for p in xi_ + bench_)
        return {"xi": [p["id"] for p in sorted(xi_, key=lambda p: (p["element_type"], -val(p)))], "lavicka": [p["id"] for p in lav],
                "c": order[0]["id"], "v": order[1]["id"], "body": round(sum(val(p) for p in xi_) + val(order[0]), 1)}
    for k, gw in enumerate(gws):
        mxi, _ = best_xi(squad, k)
        mids = {p["id"] for p in mxi}
        rec = {"kolo": gw, "moja": zostava_kola(mxi, [p for p in squad if p["id"] not in mids], k), "liga": None}
        res = free_hit_xi(k)
        if res:
            rec["liga"] = dict(zostava_kola(res[1], res[2], k), cena=round(res[3], 1))
        kola.append(rec)

    # ---------- plán prestupov na HORIZON kôl (lúčové hľadanie) ----------
    HIT = 4
    FT_VALUE = 1.0          # hodnota uloženého voľného prestupu na konci plánu
    def squad_pts(sq, k):
        xi, sc = best_xi(sq, k)
        return sc + max(p["xp"][k] for p in xi)
    def remaining(p, k):
        return sum(p["xp"][k:])
    cand_by_pos = {}
    for pos in POS:
        cand_by_pos[pos] = [p for p in players if p["element_type"] == pos and p.get("status") == "a" and p["xp"]]
    def singles(sq, bank_, k, n=10):
        ids = {p["id"] for p in sq}
        cc = {}
        for p in sq:
            cc[p["team"]] = cc.get(p["team"], 0) + 1
        out_ = []
        for o in sq:
            budget_ = bank_ + o["sell"] / 10
            ro = remaining(o, k)
            best_c = sorted((c for c in cand_by_pos[o["element_type"]] if c["id"] not in ids and c["now_cost"] / 10 <= budget_ + 1e-9
                             and (c["team"] == o["team"] or cc.get(c["team"], 0) < 3)), key=lambda c: -remaining(c, k))[:4]
            for c in best_c:
                g = remaining(c, k) - ro
                if g > 0.3:
                    out_.append((g, o, c))
        out_.sort(key=lambda x: -x[0])
        return out_[:n]
    def apply(sq, bank_, moves):
        new = list(sq); b = bank_
        for o, c in moves:
            new = [c if p["id"] == o["id"] else p for p in new]
            b += (o["sell"] - c["now_cost"]) / 10
        cc = {}
        for p in new:
            cc[p["team"]] = cc.get(p["team"], 0) + 1
        if b < -1e-9 or max(cc.values()) > 3 or len({p["id"] for p in new}) != 15:
            return None
        return new, b
    BEAM = 12
    REZERVA = 0.2           # prestupy na najbližšie kolo musia nechať v banke rezervu, inak ich zmarí aj malý rozdiel v cene
    fh_gw = NASTAVENIA.get("free_hit_kolo")
    fh_pts = {}
    if fh and fh_gw:
        for r in fh["kola"]:
            if r["kolo"] == fh_gw:
                fh_pts[fh_gw] = r["free_hit"]
    beams = [(0.0, squad, bank, free_tr, [])]
    for k, gw in enumerate(gws):
        nxt_beams = []
        if gw in fh_pts:
            # kolo s Free Hitom: hrá dočasný tím, prestupy sa nerobia a voľné prestupy sa nemenia
            for score, sq, b, f_, hist_ in beams:
                nxt_beams.append((score + fh_pts[gw], sq, b, f_, hist_ + [{"kolo": gw, "moves": [], "hit": 0, "ft": f_, "body": fh_pts[gw], "fh": True}]))
            beams = nxt_beams
            continue
        for score, sq, b, f_, hist_ in beams:
            opts = [[]]
            sg = singles(sq, b, k)
            opts += [[(o, c)] for _, o, c in sg]
            for i in range(len(sg)):
                for j in range(i + 1, len(sg)):
                    if sg[i][1]["id"] != sg[j][1]["id"] and sg[i][2]["id"] != sg[j][2]["id"]:
                        opts.append([(sg[i][1], sg[i][2]), (sg[j][1], sg[j][2])])
            for mv in opts[:40]:
                r = apply(sq, b, mv) if mv else (sq, b)
                if not r:
                    continue
                nsq, nb = r
                if k == 0 and mv and nb < REZERVA - 1e-9:
                    continue
                hits = max(0, len(mv) - f_) * HIT
                nf = min(5, max(0, f_ - len(mv)) + 1)
                pts = squad_pts(nsq, k)
                nxt_beams.append((score + pts - hits, nsq, nb, nf, hist_ + [{"kolo": gw, "moves": mv, "hit": hits, "ft": f_, "body": pts, "banka": nb}]))
        nxt_beams.sort(key=lambda x: -x[0])
        seen_b, beams = set(), []
        for bm in nxt_beams:
            key = (tuple(sorted(p["id"] for p in bm[1])), bm[3])
            if key in seen_b:
                continue
            seen_b.add(key); beams.append(bm)
            if len(beams) == BEAM:
                break
    best_plan = max(beams, key=lambda x: x[0] + x[3] * FT_VALUE)
    base = sum(fh_pts.get(gw, squad_pts(squad, k)) for k, gw in enumerate(gws))
    plan = {"volne": free_tr, "free_hit_kolo": fh_gw if fh_pts else None, "body": round(best_plan[0], 1), "bez_prestupov": round(base, 1),
            "zisk": round(best_plan[0] - base, 1), "kola": [
                {"kolo": h_["kolo"], "volne": h_["ft"], "hit": h_["hit"], "body": round(h_["body"], 1), "free_hit": h_.get("fh", False), "banka": round(h_["banka"], 1) if "banka" in h_ else None,
                 "prestupy": [{"von": card(o), "dnu": card(c)} for o, c in h_["moves"]]} for h_ in best_plan[4]]}

    # zostava na každé kolo po zapracovaní plánovaných prestupov (v kole s Free Hitom dočasný tím)
    tim_ = list(squad)
    for k, h_ in enumerate(best_plan[4]):
        if h_.get("fh"):
            kola[k]["plan"] = dict(kola[k]["liga"], nove=[], free_hit=True) if kola[k]["liga"] else None
            continue
        for o, c in h_["moves"]:
            tim_ = [c if p["id"] == o["id"] else p for p in tim_]
        pxi, _ = best_xi(tim_, k)
        pids = {p["id"] for p in pxi}
        kola[k]["plan"] = dict(zostava_kola(pxi, [p for p in tim_ if p["id"] not in pids], k),
                               nove=[p["id"] for p in tim_ if p["id"] not in squad_ids], free_hit=False)

    # ---------- Wildcard do budúcna: najlepších 15 hráčov na viac kôl ----------
    def wildcard_15(start):
        ks = range(start, len(gws))
        def score(sq):
            total = 0.0
            for k in ks:
                xi_, sc = best_xi(sq, k)
                ids = {p["id"] for p in xi_}
                total += sc + max(p["xp"][k] for p in xi_) + 0.1 * sum(p["xp"][k] for p in sq if p["id"] not in ids)
            return total
        rem = lambda p: sum(p["xp"][start:])
        cost = lambda sq: sum(p["sell"] for p in sq) / 10
        cands, sq = {}, []
        cc = {}
        for pos, n in {1: 2, 2: 5, 3: 5, 4: 3}.items():
            c = [p for p in players if p["element_type"] == pos and p.get("status") == "a" and p["xp"]]
            cheap = sorted(c, key=lambda p: (p["now_cost"], -rem(p)))
            cands[pos] = list({p["id"]: p for p in sorted(c, key=lambda p: -rem(p))[:30] + cheap[:5]}.values())
            for p in cheap:
                if n and cc.get(p["team"], 0) < 3:
                    sq.append(p); cc[p["team"]] = cc.get(p["team"], 0) + 1; n -= 1
        def ok(t):
            cnt = {}
            for p in t:
                cnt[p["team"]] = cnt.get(p["team"], 0) + 1
            return cost(t) <= squad_value + 1e-9 and max(cnt.values()) <= 3 and len({p["id"] for p in t}) == 15
        cur = score(sq)
        for _ in range(60):
            # 1) najlepšia jedna výmena podľa zisku na vynaložené peniaze
            best = None
            for i, a in enumerate(sq):
                for b in cands[a["element_type"]]:
                    t = sq[:i] + [b] + sq[i + 1:]
                    if not ok(t):
                        continue
                    g = score(t) - cur
                    if g > 0.05:
                        r = g / max(0.3, (b["sell"] - a["sell"]) / 10)
                        if best is None or r > best[0]:
                            best = (r, g, t)
            if not best:
                # 2) dvojvýmena: jedného zlacniť, druhého vylepšiť
                ups = [(rem(b) - rem(a), i, b) for i, a in enumerate(sq) for b in cands[a["element_type"]] if rem(b) - rem(a) > 1]
                downs = sorted(((rem(a) - rem(b), i, b) for i, a in enumerate(sq) for b in cands[a["element_type"]] if b["sell"] < a["sell"]), key=lambda x: x[0])[:60]
                for _, i, b in sorted(ups, key=lambda x: -x[0])[:60]:
                    for _, j, c in downs:
                        if i == j:
                            continue
                        t = list(sq); t[i] = b; t[j] = c
                        if not ok(t):
                            continue
                        g = score(t) - cur
                        if g > 0.1 and (best is None or g > best[1]):
                            best = (0, g, t)
            if not best:
                break
            cur, sq = cur + best[1], best[2]
        return sq

    wildcard = None
    wc_chip = next((c for c in chips if c["kod"] == "wildcard" and not c["pouzity"] and c["do"] >= next_gw), None)
    if wc_chip:
        start = next((k for k, gw in enumerate(gws) if gw >= wc_chip["od"]), None)
        if start is not None:
            sq = wildcard_15(start)
            own = sum(best_xi(squad, k)[1] + max(p["xp"][k] for p in best_xi(squad, k)[0]) for k in range(start, len(gws)))
            wk, total = [], 0.0
            for k in range(start, len(gws)):
                xi_, _ = best_xi(sq, k)
                ids = {p["id"] for p in xi_}
                z = zostava_kola(xi_, [p for p in sq if p["id"] not in ids], k)
                total += z["body"]
                wk.append(dict(z, kolo=gws[k]))
            wildcard = {"od": gws[start], "do_kola": gws[-1], "cena": round(sum(p["sell"] for p in sq) / 10, 1), "body": round(total, 1),
                        "zisk": round(total - own, 1), "nove": [p["id"] for p in sq if p["id"] not in squad_ids], "kola": wk}

    zapasy = []
    for fx_ in sorted(fx_by_gw.get(next_gw, []), key=lambda x: x.get("kickoff_time") or ""):
        h, a = fx_["team_h"], fx_["team_a"]
        lh, la, z = match_lambdas(h, a)
        pH, pD, pA, _ = poisson_probs(lh, la)
        zapasy.append({"domaci": teams[h]["short_name"], "hostia": teams[a]["short_name"], "domaci_cele": teams[h]["name"], "hostia_cele": teams[a]["name"],
                       "cas": fx_.get("kickoff_time"), "gol_d": round(lh, 2), "gol_h": round(la, 2),
                       "vyhra_d": round(pH, 3), "remiza": round(pD, 3), "vyhra_h": round(pA, 3),
                       "cs_d": round(math.exp(-la), 3), "cs_h": round(math.exp(-lh), 3), "kurzy": z})

    top = {}
    for pos, name in POS.items():
        c = [p for p in players if p["element_type"] == pos and p.get("status") == "a"]
        c.sort(key=lambda p: -p["xpH"])
        top[name] = [card(p) for p in c[:10]]

    out = {
        "vygenerovane": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "kolo": next_gw, "uzavierka": nxt.get("deadline_time"), "horizont": gws,
        "tim": {"nazov": entry.get("name"), "body": entry.get("summary_overall_points"), "poradie": entry.get("summary_overall_rank"),
                "banka": bank, "zostava_z_kola": picks_gw},
        "kapitan": card(caps[0]), "vicekapitan": card(caps[1]),
        "zostava": [card(p) for p in sorted(xi, key=lambda p: p["element_type"])],
        "zostava_xp": round(xi_score + caps[0]["xp1"], 2),
        "lavicka": [card(p) for p in bench],
        "kola": kola, "kola_hraci": [card(by_id[i]) for i in sorted(kola_ids)], "rozpocet": round(squad_value, 1),
        "transfery": top_tr,
        "plan": plan,
        "chipy": chips,
        "free_hit": fh,
        "wildcard": wildcard,
        "zapasy": zapasy,
        "ai": ({"suhrn": ai_raw.get("suhrn", []), "vygenerovane": ai_raw.get("vygenerovane"), "hracov": len(AI)} if AI else None),
        "kurzy": {"zapasov": len(OL), "stiahnute": odds["stiahnute"] if odds else None,
                  "zostava": odds.get("zostava_poziadaviek") if odds else None},
        "top": top,
    }
    with open("data.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    # rovnake data aj ako skript: stranka tak funguje aj otvorena priamo z disku (bez servera) a cita ju aj Adam HQ
    with open("data.js", "w", encoding="utf-8") as fh:
        fh.write("window.FPL_DATA = " + json.dumps(out, ensure_ascii=False) + ";\n")
    print("Hotovo - kolo", next_gw, "kapitan", out["kapitan"]["meno"])


if __name__ == "__main__":
    main()
