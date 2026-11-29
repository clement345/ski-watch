"""Veille logements Nouvel An : Val Thorens et Val d'Isère, groupes de 6 et de 4 personnes.

Scanne Airbnb (requête HTTP) et Booking (Chrome headless), compare avec le scan
précédent et envoie une alerte Telegram quand un logement apparaît ou baisse de prix.
Lancé toutes les heures par GitHub Actions (.github/workflows/watch.yml).
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import sys
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import urlencode

import requests

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state.json"
LOG = ROOT / "logs" / "watch.log"

# Taille du groupe -> seuils sur le prix TOTAL du logement
#   budget : alerte ✅ ; soft : au-dessus du budget mais signalé quand même
GROUPS = {
    6: {"budget": 2000, "soft": 2600},
    4: {"budget": 2000, "soft": 2600},
}
DROP_PCT = 0.05        # baisse de prix minimale pour réalerter
STOP_AFTER = date(2026, 12, 30)
DIGEST_HOUR = 9        # récap quotidien (heure de Paris)
BOOKING_EVERY = 3      # Booking (lent : Chrome) toutes les N heures
PARIS = ZoneInfo("Europe/Paris")

# Séjours testés : le séjour exact + variantes qui couvrent les dates
STAYS = [("2026-12-30", "2027-01-03"), ("2026-12-29", "2027-01-03"), ("2026-12-30", "2027-01-04")]

# Cadres géographiques : seuls les logements dans la station comptent
STATIONS = {
    "Val Thorens": {"box": (45.305, 6.600, 45.284, 6.560), "booking": "Val Thorens"},
    "Val d'Isère": {"box": (45.472, 7.012, 45.432, 6.950), "booking": "Val d'Isère"},
}

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def load_env() -> None:
    env = ROOT / ".env"  # en local ; sur GitHub les variables viennent des secrets
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def euros(s: str) -> int | None:
    digits = re.sub(r"[^\d]", "", (s or "").split(",")[0])
    return int(digits) if digits else None


def nights(ci: str, co: str) -> int:
    return (date.fromisoformat(co) - date.fromisoformat(ci)).days


# ---------------------------------------------------------------- Airbnb
def airbnb(station: str, ci: str, co: str, n: int) -> list[dict]:
    ne_lat, ne_lng, sw_lat, sw_lng = STATIONS[station]["box"]
    params = {"checkin": ci, "checkout": co, "adults": n, "ne_lat": ne_lat, "ne_lng": ne_lng,
              "sw_lat": sw_lat, "sw_lng": sw_lng, "search_by_map": "true", "zoom_level": 14,
              "search_type": "user_map_move"}
    out, cursor = [], None
    for _ in range(4):  # 4 pages max
        p = dict(params, **({"cursor": cursor} if cursor else {}))
        r = requests.get("https://www.airbnb.fr/s/homes?" + urlencode(p),
                         headers={"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9"}, timeout=30)
        r.raise_for_status()
        m = re.search(r'<script id="data-deferred-state-0"[^>]*>(.*?)</script>', r.text, re.S)
        if not m:
            raise RuntimeError("Airbnb : données introuvables (page modifiée ou blocage)")
        res = json.loads(m.group(1))["niobeClientData"][0][1]["data"]["presentation"]["staysSearch"]["results"]
        for x in res.get("searchResults", []):
            dl = x.get("demandStayListing") or {}
            if not dl:
                continue
            lid = base64.b64decode(dl["id"]).decode().split(":")[-1]
            c = dl["location"]["coordinate"]
            if not (sw_lat <= c["latitude"] <= ne_lat and sw_lng <= c["longitude"] <= ne_lng):
                continue
            price = euros(x["structuredDisplayPrice"]["primaryLine"].get("accessibilityLabel")
                          or x["structuredDisplayPrice"]["primaryLine"].get("price"))
            beds = " · ".join(m_["body"] for m_ in (x.get("structuredContent") or {}).get("mapPrimaryLine") or []
                              if m_.get("body"))
            out.append({"src": "Airbnb", "id": lid, "name": ((x.get("nameLocalized") or {}).get("localizedStringWithTranslationPreference")
                                 or x.get("subtitle") or x.get("title")),
                        "price": price, "info": beds, "rating": x.get("avgRatingLocalized") or "",
                        "url": f"https://www.airbnb.fr/rooms/{lid}?check_in={ci}&check_out={co}&adults={n}"})
        cursors = res.get("paginationInfo", {}).get("pageCursors") or []
        nxt = res.get("paginationInfo", {}).get("nextPageCursor")
        if not nxt or nxt == cursor or len(cursors) <= 1:
            break
        cursor = nxt
        time.sleep(2)
    return out


# ---------------------------------------------------------------- Booking
def booking(browser, station: str, ci: str, co: str, n: int) -> list[dict]:
    q = {"ss": STATIONS[station]["booking"], "checkin": ci, "checkout": co, "group_adults": n,
         "no_rooms": 1, "group_children": 0, "order": "price", "lang": "fr"}
    url = "https://www.booking.com/searchresults.fr.html?" + urlencode(q)
    ctx = browser.new_context(locale="fr-FR", user_agent=UA)
    try:
        pg = ctx.new_page()
        pg.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            pg.wait_for_selector('[data-testid="property-card"]', timeout=20000)
        except Exception:
            return []
        rows = pg.evaluate("""() => [...document.querySelectorAll('[data-testid="property-card"]')].map(c => ({
            name: c.querySelector('[data-testid="title"]')?.innerText || '',
            price: c.querySelector('[data-testid="price-and-discounted-price"]')?.innerText || '',
            dist: c.querySelector('[data-testid="distance"]')?.innerText || '',
            unit: (c.querySelector('[data-testid="recommended-units"]')?.innerText || '').replace(/\\n/g, ' · '),
            href: c.querySelector('a[data-testid="title-link"]')?.getAttribute('href') || ''
        }))""")
    finally:
        ctx.close()
    out = []
    for r in rows:
        if "du centre" not in r["dist"]:      # « x km de : Station » = hors station
            continue
        path = r["href"].split("?")[0]
        out.append({"src": "Booking", "id": path.rsplit("/", 1)[-1] or r["name"], "name": r["name"],
                    "price": euros(r["price"]), "info": r["unit"][:90], "rating": "",
                    "url": f"https://www.booking.com{path}?checkin={ci}&checkout={co}&group_adults={n}&no_rooms=1"
                    if path.startswith("/") else url})
    return out


# ---------------------------------------------------------------- Telegram
def send(text: str) -> None:
    if os.environ.get("DRY"):
        print("--- TELEGRAM ---\n" + text)
        return
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                      data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text, "parse_mode": "HTML",
                            "disable_web_page_preview": "true"}, timeout=30)
    if not r.ok:
        log(f"Telegram erreur {r.status_code} {r.text[:200]}")


def fmt(station: str, ci: str, co: str, n: int, x: dict, tag: str) -> str:
    e = html.escape
    pp = round(x["price"] / n)
    budget = GROUPS[n]["budget"]
    flag = "✅ dans le budget" if x["price"] <= budget else f"⚠️ +{x['price'] - budget} € au-dessus du budget"
    return (f"{tag} <b>{e(station)}</b> · 👥 {n} pers. · {x['src']}\n"
            f"<b>{e(x['name'] or '?')}</b>\n"
            f"💶 <b>{x['price']} €</b> total ({pp} €/pers) · {flag}\n"
            f"📅 {ci[8:10]}/{ci[5:7]} → {co[8:10]}/{co[5:7]} ({nights(ci, co)} nuits)"
            + (f"\n🛏 {e(x['info'])}" if x["info"] else "")
            + (f" · ⭐ {e(x['rating'])}" if x["rating"] else "")
            + f"\n<a href=\"{e(x['url'])}\">Voir l'annonce</a>")


# ---------------------------------------------------------------- main
def group_of(key: str) -> int:
    return int(key.split("|")[4])


def main() -> int:
    load_env()
    paris = datetime.now(PARIS)
    today = paris.date()
    if today > STOP_AFTER:
        log("Date dépassée, rien à faire.")
        return 0
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    # anciennes clés (avant l'ajout des groupes) = groupe de 6
    state = {(k if k.count("|") == 4 else k + "|6"): ({**v, "n": 6} if "n" not in v else v) for k, v in state.items()}
    new_group = {n: not any(group_of(k) == n for k in state) for n in GROUPS}
    now = paris.isoformat(timespec="minutes")
    seen_now, alerts, errors = {}, [], []
    do_booking = (any(new_group.values()) or bool(os.environ.get("FORCE_BOOKING"))
                  or paris.hour % BOOKING_EVERY == 0)
    sources = ["Airbnb"] + (["Booking"] if do_booking else [])

    def handle(src, station, ci, co, n, fn):
        try:
            found = fn()
        except Exception as ex:  # une source en panne ne bloque pas les autres
            errors.append(f"{src} {station} {n}p {ci}: {ex}")
            log(f"ERREUR {src} {station} {n}p {ci}->{co}: {ex}")
            return
        log(f"{src} {station} {n}p {ci}->{co}: {len(found)} logements")
        for x in found:
            if not x["price"]:
                continue
            key = f"{x['src']}|{x['id']}|{ci}|{co}|{n}"
            seen_now[key] = {"station": station, "ci": ci, "co": co, "n": n, **x}
            old = state.get(key)
            if x["price"] > GROUPS[n]["soft"] or new_group[n]:
                continue
            if old is None:
                alerts.append(fmt(station, ci, co, n, x, "🆕 Nouveau logement dispo"))
            elif x["price"] <= old["price"] * (1 - DROP_PCT):
                alerts.append(fmt(station, ci, co, n, x, f"📉 Baisse de prix ({old['price']} → {x['price']} €)"))

    for n in GROUPS:
        for station in STATIONS:
            for ci, co in STAYS:
                handle("Airbnb", station, ci, co, n, lambda: airbnb(station, ci, co, n))
                time.sleep(1.5)
    if do_booking:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL", "chrome"), headless=True)
            try:
                for n in GROUPS:
                    for station in STATIONS:
                        for ci, co in STAYS:
                            handle("Booking", station, ci, co, n, lambda: booking(browser, station, ci, co, n))
                            time.sleep(1)
            finally:
                browser.close()

    # sources non scannées ce tour-ci : on garde leurs offres telles quelles
    for k, v in state.items():
        if k.split("|")[0] not in sources and "station" in v:
            seen_now.setdefault(k, v)
    # état : dernier prix vu ; un logement disparu puis revenu réalertera
    fields = ("station", "ci", "co", "n", "src", "id", "name", "price", "info", "rating", "url")
    new_state = {k: {**{f: v.get(f) for f in fields},
                     "first_seen": state.get(k, {}).get("first_seen", now),
                     "last_seen": v.get("last_seen", now) if k.split("|")[0] not in sources else now}
                 for k, v in seen_now.items()}
    STATE.write_text(json.dumps(new_state, indent=1, ensure_ascii=False))

    for n in GROUPS:
        if new_group[n]:
            g = GROUPS[n]
            lines = [f"🎿 <b>Veille Nouvel An lancée pour {n} personnes</b> (Val Thorens + Val d'Isère)",
                     f"Tourne sur GitHub sans ton ordi : Airbnb toutes les heures, Booking toutes les {BOOKING_EVERY} h.",
                     f"Alerte si un logement apparaît ou baisse sous {g['soft']} € (✅ si ≤ {g['budget']} €)."]
            send("\n".join(lines + digest_lines(seen_now, n)))
    for a in alerts:
        send(a)
    if not any(new_group.values()) and paris.hour == DIGEST_HOUR:
        lines = ["☀️ <b>Récap du matin</b> : toujours en veille."]
        for n in GROUPS:
            lines += [f"<b>👥 {n} personnes</b>"] + digest_lines(seen_now, n)
        send("\n".join(lines))
    if len(errors) >= 3:
        send("⚠️ Veille ski : plusieurs sources en erreur\n" + html.escape("\n".join(errors[:5])))
    log(f"fin : {len(seen_now)} offres, {len(alerts)} alertes, {len(errors)} erreurs")
    return 0


def digest_lines(seen: dict, n: int) -> list[str]:
    out = []
    for station in STATIONS:
        xs = sorted((v for v in seen.values() if v["station"] == station and v.get("n", 6) == n),
                    key=lambda v: v["price"])
        if not xs:
            out.append(f"• {station} : aucun logement dispo")
            continue
        b = xs[0]
        out.append(f"• {station} : {len({(v['src'], v['id']) for v in xs})} logements, le moins cher "
                   f"<a href=\"{html.escape(b['url'])}\">{b['price']} €</a> ({b['src']}, "
                   f"{b['ci'][8:10]}/{b['ci'][5:7]}→{b['co'][8:10]}/{b['co'][5:7]}, {round(b['price'] / n)} €/pers)")
    return out


if __name__ == "__main__":
    sys.exit(main())
