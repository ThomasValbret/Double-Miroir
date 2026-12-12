# P2 — Calibration cognitive et série complexe

Base main 132083a après fusion de #76. La campagne du 11 décembre a
montré un surcoût des auxiliaires, des contributions invalides et des tâches
trop simples pour mettre en évidence un gain de raisonnement.

- Le routage explicite reste disponible (sauf refus, mode rapide,
  temporaire et restrictions existantes). Mentionner la délégation ou un
  sous-agent n'est plus suffisant pour invoquer un spécialiste.
- La longueur seule n'est plus un motif d'activation automatique pour
  comparaison/déduction/exploration; pour la délégation en effort approfondi,
  deux familles d'indices structurels distinctes sont requises. Une demande
  explicite de critique, planification, diagnostic ou exécution en effort
  approfondi conserve son traitement. Les indices restent lexicaux, pas un
  estimateur de difficulté validé. Aucun appel de classification supplémentaire.
- Le protocole privé des auxiliaires accepte un unique objet JSON nu ou
  entouré d'une seule clôture Markdown JSON. Le schéma reste strict, les clés
  dupliquées et constantes non finies sont refusées. Aucune extraction
  opportuniste depuis de la prose, aucun changement de permissions, aucun
  nettoyage des réponses destinées à l'utilisateur. Un résultat tronqué,
  un appel d'outil ou une fin anormale restent invalides.
- Le rapport distingue les passes tentées, les conseils acceptés et les
  critiques acceptées. Pour la délégation, il distingue l'appel et le reçu
  réussi. L'acceptation est structurelle, pas une preuve de qualité.
- Nouvelle série facultative cognition_complex : quatre problèmes
  combinatoires à oracle indépendant par énumération exhaustive (sac à dos
  multicritère, affectation, tournée contrainte, dénombrement). Deux paires
  plan/critique et deux paires délégation; mêmes prompts dans les deux bras.
  Rapport par cas et par bras. Les 14 paires historiques et les huit
  paires contextuelles restent inchangées.

    dm evals campaign --list-series
    dm evals campaign --plan --stages cognition_complex --repeats 3
    dm evals campaign --stages cognition_complex --repeats 1 --report cognitive-fixture.jsonl
    dm evals report cognitive-fixture.jsonl

Campagne live (à lancer explicitement avec une configuration opérateur) :

    dm evals campaign --live --config campaign.json --stages cognition_complex --repeats 3 --budget-usd 5 --max-calls 200 --output-limit 8192 --report cognitive-live.jsonl

La fixture simule seulement les échanges et réponses; elle ne mesure ni
l'intelligence ni le bénéfice réel des méthodes. Les problèmes sont fixes
et peu nombreux; aucune conclusion de gain général n'est possible sans
nouvelle campagne réelle, répétitions et corpus ouvert plus difficile.
Aucun appel payant ni migration dans ce lot.
