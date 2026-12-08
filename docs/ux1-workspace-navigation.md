# UX-1 — Navigation, conversations et projets

Base main 1b4bc18afe5a21c271a4870464f20c909a1eab4e, après PR #66 fusionnée.

- SPA embarquée choisie par défaut. Ancien frontend Vite seulement sur DM_UI_SURFACE=vite (s'il est construit). Pas de suppression du frontend alternatif.
- Historique à gauche, réellement ouvert/fermé ; recherche titre/contenu sur fils actifs (archives et temporaires : titre), filtres tous/projet/hors projet/temporaires, archives et restauration via API lifecycle existante. Liste triée par dernière activité (métadonnées des seuls fils autorisés), titre d'affichage lisible à partir du premier message pour anciennes étiquettes génériques, sans mutation de l'historique. Nouveau chat sans titre forcé pour permettre le titre local. Nouveau chat global hors projet, bouton chat garde le projet du fil courant.
- Page Projets distincte : sélection de gestion découplée du chat, affichage de l'historique d'un projet ou création explicite d'un fil dans ce projet. Aucun déplacement de fil ni création automatique de projet Personal. Pas de nouvelle migration. Brouillons locaux par conversation, erreurs de rafraîchissement visibles.
- Panneaux droits mutuellement exclusifs : inspecteur, citation, réglages ordinaires/multi, artefact. Consommation repliable sous le composeur. Sur écran étroit un seul panneau superposé, fermeture Escape. Les réglages du cycle multi restent dans la zone chat ; amélioration de fond MULTI prévue séparément.
- Chat temporaire : réutilise le contrat actuel temporary, ne mémorise pas le brouillon local ni le pointeur de reprise local. ATTENTION : le serveur persiste encore les conversations/messages/traces. Mode explicitement signalé comme NON sans conservation ; fils temporaires retrouvables dans une vue dédiée. Aucun changement de rétention serveur, aucune suppression de données. Le vrai mode sans persistance requiert un chantier backend et une qualification des runs, traces, fichiers, caches et clés. Pas de promesse de confidentialité du fournisseur.
- Le passage entre fils pendant un run principal reste interdit par les gardes actuelles. La restauration n'envoie pas de requête d'inférence. Les appels existants ne sont pas modifiés dans ce lot.

## Qualification

```bash
node --test tests/ux1_navigation.test.cjs
python -m pip install pytest playwright
python -m playwright install chromium
DM_BROWSER_TESTS=1 python -m pytest -q tests/test_ux1_browser.py
```

Six cas du fichier Node exécutés sur le texte exact du contrôleur et du test récupérés de GitHub, dans V8 avec adaptateur minimal node:test/assert et DOM fixture : tous passés. Blobs 23725d9d7bfb5738420a0f015e7a41141405f951 et ab138ac04d88e1e2331e42991a7b2a815c5108fe. Syntaxe des quatre scripts contrôlée avec le compilateur JavaScript ; vérification des IDs HTML utilisés par app.js, aucun doublon. Le nouveau parcours Playwright utilise les vrais assets et une API de test explicite, couvre anciens fils, brouillons, archives, projets, écrans étroits et exclusivité ; non exécuté dans le conteneur faute de checkout complet. Nouveau job CI dédié. Aucun appel payant, pas de qualification PostgreSQL complète ni de capture d'écran réelle. UX-2 (catalogue dynamique) et UX-3 (composer) restent séparés ; UX-4 inspecteur de fond et UX-5 harmonisation/qualification.
