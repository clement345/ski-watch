# ski-watch

Veille des logements pour le Nouvel An (groupes de 6 et de 4 personnes) à Val Thorens et Val d'Isère.

- Sources : Airbnb (données JSON de la page de recherche, filtrées par cadre géographique) et Booking (Chrome headless via Playwright, établissements « du centre » uniquement).
- Séjours testés : 30/12→03/01 et 29/12→02/01 (4 nuits). Les prix sont toujours le total du séjour : ligne « Total » du détail Airbnb (réductions et taxes comprises), prix « N nuits » de Booking (durée vérifiée).
- Alerte Telegram quand un logement apparaît ou baisse d'au moins 5 % sous 2 600 € au total (✅ si ≤ 2 000 €), seuils réglables par groupe dans `GROUPS`. Récap à 9 h.
- S'arrête tout seul après le 30/12/2026.

## Exécution

GitHub Actions (`.github/workflows/watch.yml`) : une exécution scanne en boucle toutes les 10 min (Booking une fois par heure) pendant ~5 h 20, puis se relance elle-même. Le cron horaire sert de secours si la chaîne s'interrompt.
L'état (offres déjà vues, dernier passage Booking, dernier récap) est conservé dans le cache Actions.
Secrets requis : `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

Lancer à la main : onglet Actions → watch → Run workflow (Booking inclus au premier tour).

En local : `DRY=1 python watch.py` (affiche les messages sans les envoyer).

Réglages en tête de `watch.py`.
