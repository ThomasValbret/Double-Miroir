# Lot 28 — Qualification locale reproductible

La fusion d'une PR n'est pas une preuve de réussite des tests. Quand GitHub
Actions échoue avant l'attribution d'un runner, cette recette permet de qualifier
une révision sur une machine de développement sans utiliser de compte fournisseur.

## Exécution

Depuis un checkout du candidat à qualifier, avec Git et Python >=3.12 dans
un environnement dédié :

    python -m pip install -e ".[dev]"
    python -m pytest -q tests/test_local_qualification.py
    python scripts/qualify_local.py --suite unit --report qualification-unit.jsonl

Le fichier de reçu doit être nouveau. Le lanceur utilise une archive de HEAD :
les modifications non commitées et fichiers non suivis ne sont PAS testés.
Le lanceur doit correspondre au commit archivé. Le Python courant fournit les
dépendances ; elles ne sont ni installées ni résolues implicitement par le lanceur.
Le profil unit est destiné aux hôtes où les dépendances du SDK sont disponibles,
notamment Linux et Windows ; il ne qualifie pas les installateurs natifs.

Pour le profil complet Linux, en utilisateur non-root, disposer de PostgreSQL
serveur (initdb et pg_ctl, idéalement version 16), de Bubblewrap, python3,
util-linux, Playwright et Chromium. Le serveur PostgreSQL système et Docker
ne sont pas nécessaires. Par exemple, après installation explicite des
prérequis système :

    python -m pip install playwright
    python -m playwright install chromium
    python scripts/qualify_local.py --suite full-linux \
      --pg-bin "$(pg_config --bindir)" \
      --browser-cache "$HOME/.cache/ms-playwright" \
      --report qualification-full.jsonl

Le chemin de cache est facultatif si un Chromium compatible est installé.
Aucun sudo ni téléchargement de dépendances n'est lancé par la recette.
Un hôte qui interdit les namespaces Linux peut échouer au contrôle Bubblewrap.
Ne pas remplacer ce contrôle par le backend de démonstration.

## Périmètre et preuves

| Phase | Garantie examinée |
| --- | --- |
| source | Archive du HEAD et concordance du lanceur |
| unit | Suite pytest sans DSN hérité ; les skips attendus sont comptés |
| migrations | Base PostgreSQL jetable, migrations réelles |
| postgres | Recettes durables sélectionnées du job CI, témoins requis d'inspection, multi-chat et diagnostics |
| browser | Trois parcours Playwright précis (mission, rendu et connexion, multi-chat) |
| isolation | Tests Bubblewrap, production et recette TUI trois tours image / code / contexte |
| postgres_cleanup | Arrêt du seul cluster temporaire |
| summary | Résultat dans le périmètre choisi |

Les tests produisent un JUnit temporaire. Un retour 0 de pytest ne suffit pas :
il faut au moins un test réussi, aucun échec/erreur et tous les témoins obligatoires
réellement réussis. Une phase entièrement skippée, un témoin obligatoire skippé
ou absent, une preuve manquante ou un timeout ne sont jamais des réussites.
Les autres skips sont dénombrés, pas assimilés à des passes. Le reçu JSONL
est écrit et synchronisé après chaque étape ; sans résumé final, le résultat
est incomplet. Le code de sortie est non nul en cas d'échec. Ne pas publier les
sorties brutes de pytest sans examen.

## Isolation des données

Le lanceur ne se connecte jamais à DATABASE_URL de l'opérateur. Le profil Linux
initialise un cluster temporaire neuf en loopback, port éphémère, rôle et mot de
passe SCRAM dédiés. Il ne lance aucune migration sur la base de production, ne
modifie pas de compte personnel et ne touche aucun volume Docker. Si le démarrage
est incertain, il tente l'arrêt du cluster qu'il vient de créer. Si l'arrêt
n'est pas confirmé, il conserve son répertoire plutôt que de supprimer une base
potentiellement active. Le profil unit n'initialise aucun cluster.

Chaque phase reçoit un répertoire HOME/cache/temp/data neuf et un environnement
à liste blanche, sans clés API, réglages DM, DSN, proxies ou options pytest
hérités. Les tests de transport utilisent les fixtures existantes. Aucun appel
de fournisseur payant n'est demandé. Ceci ne constitue pas un confinement
réseau ou une sandbox contre du code hostile : ne qualifier que des révisions
de confiance, sur un compte de développement. Les tests exécutent du code Python
avec les permissions du compte. Les fichiers suivis par Git font partie de
l'archive ; ne jamais versionner de secrets.

Chaque phase pytest est bornée (1800 s par défaut, --timeout ajustable).
Sur POSIX, le groupe du subprocess est tué à l'interruption ou au timeout ;
un processus qui s'en détache peut survivre. Sous Windows, seul le subprocess
direct est arrêté par ce mécanisme. Une interruption brutale de l'hôte ne
garantit pas le nettoyage ; un reçu incomplet ne prouve aucune réussite.

## Ce que cette recette ne démontre pas

Le profil full-linux ne reproduit pas tous les jobs GitHub Actions : les
démos CLI séparées, le smoke dump-dom historique, les builds installateurs et
les smokes live ne sont pas inclus en tant que phases dédiées. PostgreSQL peut
ne pas disposer de pgvector : les tests sélectionnés décident de leur portée
et leurs skips restent visibles. Ce n'est pas une preuve de qualité cognitive
des modèles réels. Les transports mock permettent de vérifier les mécanismes
du harnais, pas de conclure à une supériorité sur le modèle brut.

Le benchmark apparié avec modèles réels, budgets explicites et ablations reste
un chantier distinct, ainsi que l'installation native réelle sur Windows/x64,
Linux/x64 et Linux/ARM64.
