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
from urllib.parse import urlencode, urlparse

import requests

ROOT = Path(__file__).resolve().parent
STATE = ROOT / os.environ.get("STATE_FILE", "state.json")
META = ROOT / os.environ.get("META_FILE", "meta.json")   # dernier passage Booking, dernier récap
# Sources actives sur cette machine. Booking doit tourner depuis la France : depuis GitHub (USA)
# il affiche des prix en dollars, à la nuit et hors taxes.
ENABLED = [x.strip().capitalize() for x in os.environ.get("SOURCES", "Airbnb,Booking").split(",") if x.strip()]
WHERE = os.environ.get("RUN_WHERE", "ton Mac")
STOP = ROOT / "STOP"          # créé après la date limite : la chaîne GitHub ne se relance plus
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
SCAN_EVERY_MIN = int(os.environ.get("SCAN_EVERY_MIN", 10))   # mode boucle : un scan toutes les N minutes
BOOKING_EVERY_MIN = 60 # Booking (lent : Chrome) toutes les N minutes
PARIS = ZoneInfo("Europe/Paris")

# Séjours testés (prix toujours TOTAL pour la durée du séjour)
STAYS = [("2026-12-30", "2027-01-03"), ("2026-12-29", "2027-01-02")]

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


_AMOUNT = re.compile(r"\d{1,3}(?:[ .]\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?")


def amounts(s: str) -> list[int]:
    """Tous les montants d'un texte, centimes ignorés : « 2 110 € (initial 2 610 €) » -> [2110, 2610]."""
    s = re.sub(r"[\u202f\u00a0]", " ", s or "")
    return [int(re.sub(r"[ .]", "", m.split(",")[0])) for m in _AMOUNT.findall(s)]


def airbnb_total(sdp: dict, n_nights: int) -> int | None:
    """Prix TOTAL du séjour (toutes nuits, réductions et taxes comprises)."""
    for g in (sdp.get("explanationData") or {}).get("priceDetails") or []:
        for it in g.get("items") or []:
            if (it.get("description") or "").strip().lower() == "total":
                a = amounts(it.get("priceString"))
                if a:
                    return a[0]
    pl = sdp.get("primaryLine") or {}
    a = amounts(pl.get("discountedPrice") or pl.get("price") or pl.get("accessibilityLabel"))
    if not a:
        return None
    qual = (pl.get("qualifier") or pl.get("accessibilityLabel") or "").lower()
    return a[0] * n_nights if "nuit" in qual else a[0]   # prix affiché à la nuit -> on multiplie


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
            price = airbnb_total(x["structuredDisplayPrice"], nights(ci, co))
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
         "no_rooms": 1, "group_children": 0, "order": "price", "lang": "fr", "selected_currency": "EUR"}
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
            prices: [...c.querySelectorAll('[data-testid="price-and-discounted-price"]')].map(e => e.innerText),
            rate: c.querySelector('[data-testid="availability-rate-information"]')?.innerText || '',
            stay: c.querySelector('[data-testid="price-for-x-nights"]')?.innerText || '',
            old: c.querySelector('[data-testid="availability-rate-information"] s, s')?.innerText || '',
            dist: c.querySelector('[data-testid="distance"]')?.innerText || '',
            unit: (c.querySelector('[data-testid="recommended-units"]')?.innerText || '').replace(/\\n/g, ' · '),
            href: (c.querySelector('a[data-testid="title-link"]') || c.querySelector('a[href*="/hotel/"]'))?.getAttribute('href') || ''
        }))""")
    finally:
        ctx.close()
    out = []
    n_nights = nights(ci, co)
    for r in rows:
        if "du centre" not in r["dist"]:      # « x km de : Station » = hors station
            continue
        # Booking affiche le prix du séjour entier (« 4 nuits, 6 adultes ») : on le vérifie
        stay_n = re.search(r"(\d+)\s*nuit", r["stay"])
        if stay_n and int(stay_n.group(1)) != n_nights:
            log(f"Booking : durée inattendue « {r['stay']} » pour {r['name']}, ignoré")
            continue
        price = booking_total(r)
        if price is None:
            continue
        path = urlparse(r["href"]).path   # href relatif ou absolu
        out.append({"src": "Booking", "id": path.rsplit("/", 1)[-1] or r["name"], "name": r["name"],
                    "price": price, "info": r["unit"][:90], "rating": "",
                    "url": f"https://www.booking.com{path}?checkin={ci}&checkout={co}&group_adults={n}&no_rooms=1"
                    if path.startswith("/") else url})
    return out


def booking_total(r: dict) -> int | None:
    """Prix TOTAL du séjour sur une carte Booking, en euros. None si illisible ou pas en euros."""
    rate = re.sub(r"[\u202f\u00a0]", " ", r.get("rate") or "")
    prices = r.get("prices") or []
    if "$" in rate + "".join(prices) or ("€" not in rate + "".join(prices)):
        log(f"Booking : prix pas en euros pour {r['name']} ({(rate or ' '.join(prices))[:60]}), ignoré")
        return None
    m = re.search(r"Tarif\s*:\s*€?\s*(\d[\d .]*)", rate)          # « Tarif : € 1 509 » = total du séjour
    if m:
        return amounts(m.group(1))[0]
    old = set(amounts(r.get("old") or ""))
    vals = [v for p in prices for v in amounts(p) if v not in old] or [v for p in prices for v in amounts(p)]
    if not vals:
        return None
    if "par nuit" in rate.lower():   # prix par nuit affiché à côté du total : le total est le plus grand
        return max(vals)
    return vals[-1]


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


def scan_once(meta: dict) -> bool:
    """Un scan complet. Renvoie False si la veille est terminée (date dépassée)."""
    paris = datetime.now(PARIS)
    today = paris.date()
    if today > STOP_AFTER:
        log("Date dépassée, rien à faire.")
        STOP.touch()
        return False
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    # on oublie les offres des sources désactivées ici (ex. Booking sur GitHub, prix faussés)
    state = {k: v for k, v in state.items() if k.split("|")[0] in ENABLED}
    # anciennes clés (avant l'ajout des groupes) = groupe de 6
    state = {(k if k.count("|") == 4 else k + "|6"): ({**v, "n": 6} if "n" not in v else v) for k, v in state.items()}
    # combinaison (groupe, séjour) jamais scannée -> on l'initialise sans alerte
    new_combo = {(n, ci, co): not any(group_of(k) == n and k.split("|")[2:4] == [ci, co] for k in state)
                 for n in GROUPS for ci, co in STAYS}
    new_group = {n: all(new_combo[(n, ci, co)] for ci, co in STAYS) for n in GROUPS}
    now = paris.isoformat(timespec="minutes")
    seen_now, alerts, errors = {}, [], []
    last_bk = meta.get("last_booking")
    do_booking = "Booking" in ENABLED and (any(new_combo.values()) or bool(os.environ.get("FORCE_BOOKING")) or not last_bk
                  or (paris - datetime.fromisoformat(last_bk)).total_seconds() >= BOOKING_EVERY_MIN * 60 - 30)
    os.environ.pop("FORCE_BOOKING", None)   # seulement au premier tour de la boucle
    if do_booking:
        meta["last_booking"] = paris.isoformat()
    sources = (["Airbnb"] if "Airbnb" in ENABLED else []) + (["Booking"] if do_booking else [])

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
            if old and old.get("price", 0) > 100000:   # ancien prix mal lu (bug prix barré corrigé)
                old = None
            if x["price"] > GROUPS[n]["soft"] or new_combo[(n, ci, co)]:
                continue
            if old is None:
                alerts.append(fmt(station, ci, co, n, x, "🆕 Nouveau logement dispo"))
            elif x["price"] <= old["price"] * (1 - DROP_PCT):
                alerts.append(fmt(station, ci, co, n, x, f"📉 Baisse de prix ({old['price']} → {x['price']} €)"))

    for n in GROUPS if "Airbnb" in sources else []:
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
            lines = [f"🎿 <b>Veille {' + '.join(ENABLED)} lancée pour {n} personnes</b> (Val Thorens + Val d'Isère)",
                     f"Tourne sur {WHERE}, scan toutes les {SCAN_EVERY_MIN} min. Prix = total du séjour, taxes comprises.",
                     f"Alerte si un logement apparaît ou baisse sous {g['soft']} € (✅ si ≤ {g['budget']} €)."]
            send("\n".join(lines + digest_lines(seen_now, n)))
    for n in GROUPS:
        if new_group[n]:
            continue
        for ci, co in STAYS:
            if new_combo[(n, ci, co)]:
                xs = sorted((v for k, v in seen_now.items() if v.get("n") == n and v["ci"] == ci and v["co"] == co),
                            key=lambda v: v["price"])
                lines = [f"📅 <b>Nouvelles dates surveillées</b> : {ci[8:10]}/{ci[5:7]} → {co[8:10]}/{co[5:7]} "
                         f"({nights(ci, co)} nuits) · 👥 {n} pers."]
                for station in STATIONS:
                    b = next((v for v in xs if v["station"] == station), None)
                    lines.append(f"• {station} : " + (f"le moins cher <a href=\"{html.escape(b['url'])}\">{b['price']} €</a> "
                                                      f"au total ({round(b['price'] / n)} €/pers, {b['src']})" if b
                                                      else "aucun logement dispo"))
                send("\n".join(lines))
    for a in alerts:
        send(a)
    if not any(new_group.values()) and paris.hour == DIGEST_HOUR and meta.get("digest") != str(today):
        meta["digest"] = str(today)
        lines = [f"☀️ <b>Récap du matin {' + '.join(ENABLED)}</b> : toujours en veille."]
        for n in GROUPS:
            lines += [f"<b>👥 {n} personnes</b>"] + digest_lines(seen_now, n)
        send("\n".join(lines))
    if len(errors) >= 3:
        send("⚠️ Veille ski : plusieurs sources en erreur\n" + html.escape("\n".join(errors[:5])))
    log(f"fin : {len(seen_now)} offres, {len(alerts)} alertes, {len(errors)} erreurs")
    return True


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


def main() -> int:
    """Un scan, ou en boucle pendant LOOP_MINUTES minutes (mode GitHub Actions)."""
    load_env()
    meta = json.loads(META.read_text()) if META.exists() else {}
    loop_min = float(os.environ.get("LOOP_MINUTES") or 0)
    end = time.time() + loop_min * 60
    while True:
        t0 = time.time()
        try:
            alive = scan_once(meta)
        except Exception as ex:   # un tour raté ne doit pas casser la boucle
            log(f"ERREUR tour de scan : {ex!r}")
            alive = True
        META.write_text(json.dumps(meta))
        if not alive:
            return 0
        wait = SCAN_EVERY_MIN * 60 - (time.time() - t0)
        if time.time() + max(wait, 0) >= end:
            return 0
        time.sleep(max(wait, 0))


if __name__ == "__main__":
    sys.exit(main())
