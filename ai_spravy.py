# AI súhrn správ pred uzávierkou kola (Claude API + vyhľadávanie na webe).
# Spúšťa sa v GitHub Actions po fpl.py. Zapíše ai.json, ktorý fpl.py pri ďalšom behu použije
# na úpravu šance, že hráč nastúpi. Bez kľúča ANTHROPIC_API_KEY sa nič nedeje.
#
# Kedy beží: najviac 36 h pred uzávierkou, a znova najskôr po 12 h (aby to stálo ~1-2 € za kolo).
# Ručne: v GitHube Actions → FPL update → Run workflow → zaškrtni "AI súhrn hneď".

import datetime, json, os, sys

AI_FILE = "ai.json"
WINDOW_H = 36       # koľko hodín pred uzávierkou sa začne
REFRESH_H = 12      # najkratší odstup medzi dvoma behmi
MODEL = "claude-opus-5-5"


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def due(data):
    if os.environ.get("FORCE_AI") == "1":
        return True
    deadline = datetime.datetime.fromisoformat(data["uzavierka"].replace("Z", "+00:00"))
    hours = (deadline - now()).total_seconds() / 3600
    if hours <= 0 or hours > WINDOW_H:
        return False
    if os.path.exists(AI_FILE):
        with open(AI_FILE, encoding="utf-8") as fh:
            old = json.load(fh)
        if old.get("kolo") == data["kolo"]:
            age = (now() - datetime.datetime.fromisoformat(old["vygenerovane"])).total_seconds() / 3600
            if age < REFRESH_H:
                return False
    return True


def watched_players(data):
    """Hráči, na ktorých záleží: tvoj tím, hráči z plánu prestupov, Free Hit tím a top kandidáti na kapitána."""
    out = {}
    def add(p):
        out.setdefault(p["id"], p)
    for p in data["zostava"] + data["lavicka"]:
        add(p)
    for k in (data.get("plan") or {}).get("kola", [])[:2]:
        for t in k["prestupy"]:
            add(t["dnu"])
    fh = data.get("free_hit") or {}
    for r in fh.get("kola", []):
        if r["kolo"] == (data.get("plan") or {}).get("free_hit_kolo"):
            for p in r["zostava"]:
                add(p)
    top = sorted((p for v in data["top"].values() for p in v), key=lambda p: -p["xp1"])[:8]
    for p in top:
        add(p)
    return list(out.values())


def main():
    with open("data.json", encoding="utf-8") as fh:
        data = json.load(fh)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("AI: chýba ANTHROPIC_API_KEY, preskakujem.")
        return
    if not due(data):
        print("AI: teraz netreba (mimo okna pred uzávierkou alebo nedávno bežalo).")
        return

    import anthropic
    client = anthropic.Anthropic()
    players = watched_players(data)
    roster = "\n".join(f"{p['id']} | {p['meno']} ({p.get('meno_cele') or ''}) | {p['tim']} | {p['poz']} | FPL správa: {p.get('sprava') or '-'}" for p in players)
    gw, deadline = data["kolo"], data["uzavierka"]

    # 1) vyhľadávanie: zistí aktuálne správy (tlačovky, zranenia, predpokladané zostavy)
    task = (
        f"Today is {now():%Y-%m-%d}. Fantasy Premier League gameweek {gw} has its deadline at {deadline} (UTC).\n"
        "Search the web for the latest team news for these Premier League players: injuries, suspensions, illness, "
        "manager press-conference comments, expected line-ups and rotation risk. Prefer reliable sources "
        "(club sites, BBC Sport, Sky Sports, The Athletic, Premier League injury news, press conferences) and news "
        "from the last 4 days. Group searches by club to save searches.\n\n"
        "Players (id | name | club | position | current FPL flag):\n" + roster + "\n\n"
        "Then write a factual report: for every player you found news about, give the news, its date and source, and "
        "your estimate of the chance (0-100 %) that he plays at least 60 minutes in gameweek " + str(gw) + ". "
        "Mention players with no news only in one line at the end. Do not guess when there is no information."
    )
    messages = [{"role": "user", "content": task}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 10}]
    report_parts = []
    for _ in range(4):           # pause_turn: server môže beh prerušiť, pokračujeme rovnakou požiadavkou
        resp = client.messages.create(model=MODEL, max_tokens=16000, tools=tools, messages=messages,
                                      output_config={"effort": "medium"})
        if resp.stop_reason == "refusal":
            print("AI: model odmietol požiadavku, preskakujem.")
            return
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason != "pause_turn":
            report_parts = [b.text for m in messages if m["role"] == "assistant" for b in m["content"] if b.type == "text"]
            break
    report = "\n".join(report_parts).strip()
    if not report:
        print("AI: žiadny výsledok.")
        return

    # 2) prevod správy na presné dáta (štruktúrovaný výstup, po slovensky)
    schema = {
        "type": "object",
        "properties": {
            "suhrn": {"type": "array", "items": {"type": "string"}},
            "hraci": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "sanca_nastupu": {"type": "integer"},
                    "dovod": {"type": "string"},
                    "zdroj": {"type": "string"},
                },
                "required": ["id", "sanca_nastupu", "dovod", "zdroj"],
                "additionalProperties": False,
            }},
        },
        "required": ["suhrn", "hraci"],
        "additionalProperties": False,
    }
    conv = client.messages.create(
        model=MODEL, max_tokens=8000, output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": (
            "Convert this team-news report into JSON for a Slovak FPL app.\n"
            "- suhrn: 3 to 6 short bullet points in Slovak (natural, simple language) with the most important news for this manager.\n"
            "- hraci: only players from the list below that the report has actual news about. id must be the id from the list. "
            "sanca_nastupu = chance 0-100 that he plays 60+ minutes. dovod = one short Slovak sentence. zdroj = source name and date.\n\n"
            "Player list (id | name | club):\n" + "\n".join(f"{p['id']} | {p['meno']} | {p['tim']}" for p in players) +
            "\n\nReport:\n" + report)}])
    if conv.stop_reason in ("refusal", "max_tokens"):
        print("AI: prevod sa nepodaril:", conv.stop_reason)
        return
    out = json.loads(next(b.text for b in conv.content if b.type == "text"))
    ids = {p["id"]: p for p in players}
    out["hraci"] = [dict(h, meno=ids[h["id"]]["meno"], tim=ids[h["id"]]["tim"], sanca_nastupu=max(0, min(100, h["sanca_nastupu"])))
                    for h in out["hraci"] if h["id"] in ids]
    out.update({"kolo": gw, "vygenerovane": now().isoformat(), "model": MODEL})
    with open(AI_FILE, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print(f"AI: hotovo, {len(out['hraci'])} hráčov so správami.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:       # AI je doplnok: chyba nesmie zhodiť aktualizáciu dát
        print("AI: chyba", type(e).__name__, e)
        sys.exit(0)
