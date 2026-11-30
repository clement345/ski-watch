# ski-watch

Veille des logements pour le Nouvel An (groupes de 6 et de 4 personnes) à Val Thorens et Val d'Isère.

- Sources : Airbnb (données JSON de la page de recherche, filtrées par cadre géographique) et Booking (Chrome headless via Playwright, établissements « du centre » uniquement).
- Séjours testés : 30/12→03/01 et 29/12→02/01 (4 nuits). Les prix sont toujours le total du séjour : ligne « Total » du détail Airbnb (réductions et taxes comprises), prix « N nuits » de Booking (durée vérifiée).
- Alerte Telegram uniquement pour les nouvelles annonces sous 2 600 € au total (✅ si ≤ 2 000 €), une seule fois par annonce, toutes variantes (groupe, dates) réunies dans un message. Les annonces déjà en ligne au démarrage sont considérées comme connues. Seuils réglables par groupe dans `GROUPS`.
- S'arrête tout seul après le 30/12/2026.

## Exécution

- **Airbnb** : GitHub Actions (`.github/workflows/watch.yml`, `SOURCES=Airbnb`). Une exécution scanne en boucle toutes les 10 min pendant ~5 h 20, puis se relance elle-même ; le cron horaire sert de secours. État dans le cache Actions. Secrets : `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
- **Booking** : en local depuis la France (`SOURCES=Booking`, toutes les 20 min via launchd). Depuis les serveurs GitHub (USA), Booking affiche des prix en dollars, à la nuit et hors taxes : inutilisables. `tools/check_booking.py` montre ce que Booking renvoie.

Les prix envoyés sont toujours le total du séjour, taxes comprises.

Lancer à la main : onglet Actions → watch → Run workflow (Booking inclus au premier tour).

En local : `DRY=1 python watch.py` (affiche les messages sans les envoyer).

Réglages en tête de `watch.py`.
