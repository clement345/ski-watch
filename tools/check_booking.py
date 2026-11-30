"""Affiche ce que Booking renvoie au bot (prix, durée, taxes) pour vérifier qu'il s'agit du total du séjour."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import watch  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

with sync_playwright() as pw:
    b = pw.chromium.launch(channel="chrome", headless=True)
    ctx = b.new_context(locale="fr-FR", user_agent=watch.UA)
    pg = ctx.new_page()
    pg.goto("https://www.booking.com/searchresults.fr.html?ss=Val+Thorens&checkin=2026-12-29&checkout=2027-01-02"
            "&group_adults=4&no_rooms=1&group_children=0&order=price&lang=fr", wait_until="domcontentloaded")
    pg.wait_for_selector('[data-testid="property-card"]', timeout=20000)
    print(pg.evaluate("""() => [...document.querySelectorAll('[data-testid="property-card"]')].slice(0, 5).map(c =>
        [c.querySelector('[data-testid="title"]')?.innerText,
         c.querySelector('[data-testid="price-for-x-nights"]')?.innerText,
         c.querySelector('[data-testid="price-and-discounted-price"]')?.innerText,
         c.querySelector('[data-testid="taxes-and-charges"]')?.innerText].join(' | ')).join('\\n')"""))
    pg.goto("https://www.booking.com/hotel/fr/pierre-vacances-les-temples-du-soleil.fr.html?checkin=2026-12-29"
            "&checkout=2027-01-02&group_adults=4&no_rooms=1", wait_until="domcontentloaded")
    pg.wait_for_timeout(6000)
    t = pg.inner_text("body").replace(" ", " ").replace("\xa0", " ")
    print("--- page annonce :", " / ".join(sorted(set(re.findall(r"Tarif pour \d+ nuits?|Prix pour \d+ nuits?|par nuit", t)))))
    i = t.find("Studio avec Alcôve")
    print(re.sub(r"\s+", " ", t[i:i + 500]))
    print("--- fonction du bot :")
    for x in watch.booking(b, "Val Thorens", "2026-12-29", "2027-01-02", 4)[:5]:
        print(x["price"], "|", x["name"])
    b.close()
