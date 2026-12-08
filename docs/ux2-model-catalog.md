# UX-2 — Catalogue dynamique et identité des modèles

Base: main f712ed6123e33d5d430267a41752605cef5db13e, PR #67 fusionnée.

- GET /providers expose les modèles configurés par connexion et leur identité exacte, la révision et les capacités déclarées du pack. Aucun appel réseau lors de la lecture du catalogue. Les modèles d'autres profils ne sont pas inclus.
- POST /connections/{id}/discover-models, action explicite après authentification, lit le catalogue du transport configuré sans inférence. OpenAI-compatible (OpenAI, Mistral, Ollama v1 inclus), Anthropic et Gemini. Requête GET bornée, pas de redirection, erreurs sans corps fournisseur ni secret. Pagination Anthropic/Gemini bornée à cinq pages, taille et nombre de résultats bornés. Les modèles Gemini non génératifs ne sont pas proposés. La liste peut être partielle et n'établit pas l'aptitude à chatter des modèles OpenAI-compatible.
- La découverte ne modifie ni modèles, ni révision, ni qualification. Ajout explicite des modèles sélectionnés via PATCH avec révision attendue ; refus si la connexion a changé. Pas de remplacement silencieux d'un modèle retiré : le composeur bloque l'envoi jusqu'au nouveau choix. Les démos restent disponibles selon la politique existante.
- Les contrôles natifs et les capacités déclarées ne sont pas des preuves d'inférence. Aucun prix ni fenêtre réelle inventés.
- Qualification: tests HTTP/MockTransport sans appel payant et parcours Chromium existant étendu à la perte de sélection. Le mode temporaire, la refonte du composeur (UX-3), l'inspecteur (UX-4), et les contrôles multi-chat restent des lots distincts. Pas de migration.
