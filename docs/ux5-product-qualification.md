# UX-5 — Harmonisation et qualification globale

Base main 841d7ba7e67eccd774a89f752579c8831a889716 (PR #70 fusionnée).

- Le démarrage distingue authentification et disponibilité des panneaux. Seule une réponse 401/403 de la vérification initiale invalide le jeton local. Un échec optionnel de catalogue/bibliothèque/canvas/prompts laisse la session et le brouillon intacts, avec une relance explicite. La reprise relit le fil seulement si l'hydratation initiale a échoué.
- Dernier rafraîchissement du catalogue faisant autorité; aucun résultat d'une ancienne session n'est livré au consommateur. En cas d'échec du catalogue, les sélecteurs sont vidés sans effacer le choix mémorisé. Pas de repli implicite. La relance ne fait pas d'inférence.
- Pointeurs de reprise rattachés au profil authentifié, pas d'héritage d'une sélection de transport d'un autre compte. Les brouillons historiques restent stockés par UUID, lus seulement après sélection d'un fil autorisé. Aucun effacement de brouillons ni changement de rétention serveur. Le démarrage sans fil actif crée un fil hors projet, jamais sur la base d'un ancien project_id local.
- Focus visible, navigation courante signalée, chargement bibliothèque/canvas à l'ouverture. Pas de seconde SPA.
- Témoin Playwright sur les assets distribués : parcours UX-1 à UX-4 existants, panne catalogue et bibliothèque, conservation de la session/du brouillon, aucun POST message, relance et sélection exacte. Les jobs PostgreSQL, Chromium HTTP, transport et installateurs restent inchangés. Aucun appel payant.
- Restent hors de cette qualification : disponibilité publique réelle AllModels, factures fournisseur, qualité de réponse comparée aux API brutes, modes de recherche et connecteurs live, vrai chat sans conservation serveur. Le parcours de test ne prouve pas ces propriétés. Aucun changement de schéma.
