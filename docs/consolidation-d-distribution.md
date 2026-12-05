# Lot D — Distribution, migrations et mises à niveau

Base : main fe6e46822ddaa725e5b63f3cf8ea0bcc08957979 (PR #64 fusionnée).

## Défauts corrigés
- Le wheel ne dépend plus de chemins remontant vers le dépôt pour les migrations, les recettes sandbox et les évaluations. Les 25 migrations actuelles, les ressources d'évaluation et les recettes sont embarquées par Hatchling dans le wheel et la distribution source ; SPA statique déjà incluse dans le paquet. Le bundle natif inclut les entrées de build correspondantes, et installe le paquet non éditable. Le chemin de ressources ne dépend pas du cwd, rejette les chemins absolus, Windows et les traversées.
- Le catalogue exige une séquence SQL continue, sans doublons, initialisation présente et fichiers non vides. Le migrateur utilise un verrou consultatif transactionnel, vérifie historique, empreintes et absence de migrations futures, puis applique la totalité des migrations en attente dans une transaction. Les anciennes lignes sans empreinte restent explicitement non vérifiées ; aucun hash historique inventé. Relecture des 25 SQL : aucune instruction explicite BEGIN/COMMIT/ROLLBACK, VACUUM, CREATE INDEX CONCURRENTLY ou ALTER SYSTEM repérée en début de ligne (analyse statique, pas exécution SQL).
- Docteur/serve contrôlent l'intégrité de la base et refusent les historiques incompatibles. Les clés existantes sont vérifiées par déchiffrement avant démarrage géré.
- Upgrade explicite depuis GUI ou console. Voir [procédure](desktop_installer.md#mise-à-niveau-explicite-lot-d). Dump custom vérifié via pg_restore --list, données locales et marqueur d'origine, manifeste SHA-256 et empreinte de l'identité logique (nom/OID de base + IDs des comptes et droits admin). Le runtime est remplacé seulement après sauvegarde. Avant migration, l'identité est vérifiée à nouveau. Reprise avec le même paquet et sauvegarde inchangée, pas de réinitialisation de compte ou de moteur, pas de démarrage partiel. La sauvegarde reste après purge. Pas de restauration automatique ; une restauration réelle et indépendante n'est pas encore qualifiée. Les sauvegardes ne sont pas chiffrées par ce mécanisme, le dossier doit être privé.
- Licence : le champ MIT du pyproject contredisait le fichier LICENSE Apache 2.0 existant. Les métadonnées pointent maintenant vers ce fichier, sans modification de son texte. Dépendances dev psutil/build ajoutées pour éviter le saut des tests gestionnaire et faciliter la qualification. Les dépendances de production et le runtime PostgreSQL ne sont pas entièrement verrouillés par plateforme ; aucun prétendu lock généré sans résolution.
- CI : job autonome de construction du sdist puis wheel, comparaison des ressources au dépôt, installation fraîche hors du checkout, vérification des routes UI et du CLI evals. Les smokes susceptibles de facturer sont réservés à un workflow_dispatch explicite. Matrix des installateurs étendue aux ressources et tests d'upgrade. Le parcours d'acceptation crée une deuxième archive avec une vraie migration additive, vérifie compte, conversation et clé après upgrade, désinstallation et réinstallation.

## Exécuter localement (checkout propre, Python 3.12)
```bash
python -m pip install -e ".[dev]"
python -m pytest -q tests/test_consolidation_d_core.py tests/test_consolidation_d_upgrade.py
python -m build --outdir dist/qualification
python scripts/verify_distribution.py --wheel dist/qualification/*.whl
```
Pour la recette PostgreSQL, utiliser une base dédiée de test et DATABASE_URL :
```bash
python -m pytest -q tests/test_consolidation_d_pg.py
```
Pour le cycle natif sans Docker, installer uv/Pixi puis :
```bash
python scripts/installer/acceptance.py --mode native
```
Docker et base externe ont aussi leurs modes d'acceptation. Ne jamais utiliser
une base de production comme fixture.

## Reçu de qualification au moment de la publication
18 tests isolés PASS (0,09 s, Python 3.13.5). Blobs Git vérifiés :
- resources.py : 875e7b81303de8a0995a102c89c95ae91d6ed27e
- migration_catalog.py : ea17c9d33d68406a024bfd8a368d62a29d742e09
- test_consolidation_d_core.py : 172965fedf7a9efc9f11345fb16b33ae48cdf2cb

Ces tests utilisent une fixture minimale de package, pas le checkout complet.
5 tests du gestionnaire et 1 test PostgreSQL supplémentaires écrits, non exécutés
dans le conteneur. Pas de DNS GitHub ni de checkout complet, build/hatchling,
psycopg, pg_dump et initdb indisponibles. Aucun wheel ni exécutable natif
effectivement produit localement ; aucun appel payant. Les précédents workflows
CI ont échoué sans steps ni logs (la requête du log du job unit renvoie
BlobNotFound). Cause non démontrée ; le nouveau job donne une qualification
indépendante si les runners exécutent les étapes. Aucun contournement de la CI.
