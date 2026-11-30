"""Affiche ce que Booking renvoie au bot (texte brut des cartes) pour vérifier le prix du séjour."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import watch  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

with sync_playwright() as pw:
    b = pw.chromium.launch(channel="chrome", headless=True)
    ctx = b.new_context(locale="fr-FR", user_agent=watch.UA, extra_http_headers={"Accept-Language": "fr-FR,fr;q=0.9"})
    pg = ctx.new_page()
    pg.goto("https://www.booking.com/searchresults.fr.html?ss=Val+Thorens&checkin=2026-12-29&checkout=2027-01-02"
            "&group_adults=4&no_rooms=1&group_children=0&order=price&lang=fr&selected_currency=EUR",
            wait_until="domcontentloaded")
    pg.wait_for_selector('[data-testid="property-card"]', timeout=20000)
    for t in pg.evaluate("""() => [...document.querySelectorAll('[data-testid="property-card"]')].slice(0, 2).map(c => c.innerText)"""):
        print("=== CARTE ===\n" + t.replace("\n", " ¦ ")[:900])
    for t in pg.evaluate("""() => [...document.querySelectorAll('[data-testid="property-card"]')].slice(0, 2).map(c =>
        [...c.querySelectorAll('[data-testid]')].map(e => e.getAttribute('data-testid') + '=' + e.innerText.replace(/\\n/g, ' ').slice(0, 60)).filter(s => /€|\\$|nuit|tax/i.test(s)).join(' || '))"""):
        print("=== TESTIDS ===\n" + t)
    b.close()
