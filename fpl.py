# FPL AI asistent - faza 1
# Stiahne data z oficialneho FPL API, spocita ocakavane body (xPts)
# a ulozi odporucania do data.json, ktory zobrazuje index.html.

import json, math, os, urllib.request, datetime

TEAM_ID = int(os.environ.get("FPL_TEAM_ID", "1168956"))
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
            atk_f = att[tid] * leak[opp]                    # ocakavane goly timu vs. priemer
            lam_against = avg * att[opp] * leak[tid]        # ocakavane inkasovane goly
            if home:
                atk_f *= 1.08
                lam_against *= 0.92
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
            "poz": POS[p["element_type"]], "cena": p["now_cost"] / 10,
            "xp1": p["xp1"], "xpH": p["xpH"], "forma": f(p.get("form")),
            "vlastnictvo": f(p.get("selected_by_percent")),
            "stav": p.get("status"), "sprava": p.get("news") or "",
            "zapasy": nextopp, "fx": fx, "xp": p["xp"],
            "meno_cele": f"{p.get('first_name','')} {p.get('second_name','')}".strip(),
            "body": p.get("total_points"), "goly": p.get("goals_scored"), "asist": p.get("assists"),
            "cs": p.get("clean_sheets"), "minuty": p.get("minutes"),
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

    # najlepsie jednotlive transfery (horizont HORIZON kol)
    club_count = {}
    for p in squad:
        club_count[p["team"]] = club_count.get(p["team"], 0) + 1
    squad_ids = {p["id"] for p in squad}
    transfers = []
    for out in squad:
        budget = bank + out["now_cost"] / 10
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
    squad_value = sum(p["now_cost"] for p in squad) / 10 + bank
    pool = [p for p in players if p.get("status") in ("a", "d") and p["xp"]]

    def free_hit_xi(k):
        val = lambda p: p["xp"][k]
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
                budget = squad_value - sum(p["now_cost"] for p in bench) / 10
                # štart: najlepší podľa bodov, potom lacnejšie výmeny s najmenšou stratou, kým sedí rozpočet a kluby
                cand = {pos: sorted([p for p in pool if p["element_type"] == pos], key=lambda p: -val(p))[:60] for pos in POS}
                xi = []
                for pos, n in need.items():
                    xi += cand[pos][:n]
                def clubs_ok(team):
                    cnt = {}
                    for p in team + bench:
                        cnt[p["team"]] = cnt.get(p["team"], 0) + 1
                    return max(cnt.values()) <= 3
                def cost(team):
                    return sum(p["now_cost"] for p in team) / 10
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
                            save = (a["now_cost"] - b["now_cost"]) / 10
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
        pool_ids.update(p["id"] for p in squad)
        cheapest = {pos: sorted([p for p in players if p["element_type"] == pos and p.get("status") == "a"], key=lambda p: p["now_cost"])[:6] for pos in POS}
        for c in cheapest.values():
            pool_ids.update(p["id"] for p in c)
        fh["pool"] = [card(by_id[i]) for i in sorted(pool_ids)]
        if fh["kola"]:
            fh["odporucane"] = max(fh["kola"], key=lambda r: r["zisk"])["kolo"]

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
        "transfery": top_tr,
        "chipy": chips,
        "free_hit": fh,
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
