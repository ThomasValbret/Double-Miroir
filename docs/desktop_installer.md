# Installateur graphique et gestion du serveur

## Téléchargement et prérequis

Workflow GitHub Actions **Desktop installers**, onglet Artifacts de l'exécution
correspondant au commit souhaité. Trois paquets : Windows x64 (.exe),
Linux x64 et Linux ARM64 (aarch64). Chaque archive Actions contient le fichier
exécutable et son SHA-256. Extraire l'archive ; sous Linux, rendre le fichier
exécutable si nécessaire (chmod +x). Pas de Python ni Git préinstallés pour
l'exécutable construit. Sous Linux, une session graphique X11/Wayland avec
XWayland et les bibliothèques système usuelles de Tk sont nécessaires. Le
binaire Linux cible glibc (pas Alpine/musl) et n'est pas signé ; sous Windows
SmartScreen peut signaler un exécutable non signé.

Le gestionnaire installe son propre CPython 3.12 via uv (Python standalone),
son venv et les dépendances du projet. Connexion réseau requise au premier
install et pour reconstruire les dépendances. Aucun pip global ni changement
du PATH. Le paquet embarque uniquement le code et migrations du commit,
pas les clés, la base ou les fichiers .env.

La persistance est obligatoire : choisir PostgreSQL géré (par défaut) ou
un PostgreSQL existant, dans une base exclusivement dédiée à Double-Miroir.
Le mode géré nécessite Docker local déjà installé et démarré, en mode
conteneurs Linux sous Windows (Docker Desktop/WSL2). Le bouton Prérequis Docker
ouvre la procédure officielle. Le gestionnaire ne demande ni sudo ni UAC,
n'installe pas de moteur système et ne change pas les groupes d'utilisateurs.
Sur un Linux sans Docker (notamment certains conteneurs Chromebook), utiliser
une base PostgreSQL accessible ; pgvector facultatif pour le chat.
L'URI d'une base distante doit imposer sslmode=verify-full, et sa CA doit être
accessible au client libpq. Le gestionnaire applique les migrations après
confirmation de l'usage d'une base dédiée, ne supprime jamais une base externe.

## Parcours graphique

1. Choisir un répertoire **vide et privé**, adresse IP ou localhost, port
   1–65535 (défaut 127.0.0.1:8443), mode de base.
2. Choisir email et mot de passe admin initial (12 caractères au minimum).
   Le mot de passe initial n'est ni conservé par le gestionnaire ni mis
   en argument de commande. Pour une base déjà initialisée, utiliser le
   compte existant.
3. Installer et démarrer. Les journaux d'étapes sont visibles ; le navigateur
   s'ouvre uniquement après une réponse HTTPS authentifiée par le certificat
   local, avec identifiant d'instance et persistance vérifiés.
4. Conserver l'exécutable : il sert aussi de gestionnaire après installation.
   Fermer le gestionnaire laisse tourner le serveur. Le rouvrir sur le même
   dossier retrouve le processus via reçu, PID, heure de création,
   chemin d'entrée et token propre au démarrage.
5. Pour changer l'adresse, arrêter, modifier puis appliquer et redémarrer.
   Toute adresse non loopback exige une confirmation. Le certificat auto-signé
   contient localhost, loopbacks et l'IP exacte choisie. Une adresse wildcard
   ne certifie pas toutes les IP distantes : préférer l'IP LAN exacte. Le
   gestionnaire ne modifie pas le pare-feu, n'ajoute pas de CA au système et
   ne configure pas de proxy public. Vérifier/faire confiance explicitement
   au certificat local dans le navigateur si nécessaire. L'inscription
   applicative est accessible sur l'interface exposée : ne pas exposer
   directement à Internet.

## Maintenance

- Démarrer/ouvrir/restart : vérifie port, schéma, admin, clé et TLS.
- Arrêter : demande locale au processus exact de sortir via Uvicorn,
  sans interrompre un autre processus occupant le port. Le kill forcé est
  distinct et demande confirmation ; peut interrompre des runs et rendre
  des effets incertains. Ne pas rejouer automatiquement.
- Docteur : sondes de l'intégrité du paquet, Python, dépendances, import,
  PostgreSQL, migrations, clé, certificat, processus/port/HTTPS et
  capacités locales. Ne déclenche aucun appel LLM ni réparation.
- Réparer : arrête le serveur, restaure le code du **même** paquet, recrée
  le Python privé, son venv et ses caches, réinstalle les dépendances, démarre/répare la base gérée et
  applique les migrations manquantes, renouvelle le certificat si nécessaire,
  relance. Aucun reset de compte ni effacement de mémoire. En cas de perte
  de la clé Fernet avec connexions existantes, restaure la clé originale
  depuis une sauvegarde ; la réparation refuse d'en inventer une autre.
  Une mise à niveau de version ou une migration de base reste une
  opération distincte, non automatisée par cette version.
- Désinstaller : arrête le serveur, supprime le conteneur identifié par
  les labels d'installation, le code, CPython privé, venv et caches uv.
  Conserve volume PostgreSQL, objets, clés et configuration pour réinstallation.
- Purge totale : confirmation textuelle EFFACER, supprime aussi le volume
  appartenant à l'installation et les données locales. Ne touche jamais les
  données externes, Docker système, images potentiellement partagées,
  dépendances d'autres applications ni fichiers étrangers dans le dossier.
  Supprimer ensuite l'exécutable téléchargé si désiré. Le marqueur de
  verrouillage vide peut subsister. Ne pas utiliser docker system prune.

La configuration et les clés se trouvent dans le dossier privé choisi
(par défaut LOCALAPPDATA/Double-Miroir ou XDG_DATA_HOME/double-miroir).
Sauvegarder ensemble la base/volume, le répertoire data et le marqueur
.dm-install.json (contient les identifiants PostgreSQL). Restreindre les
ACL ; ce fichier ne doit pas être partagé ou versionné. Le diagnostic
ne les affiche pas. Le gestionnaire n'est pas un coffre-fort chiffré.

## Compatibilité d'exécution

Le serveur HTTP et la gestion du contexte, mémoire, corpus, modèles, fichiers
et artefacts fonctionnent nativement sur Windows/Linux, sous réserve de
qualification CI. Les appels OS Linux ne sont pas importés comme une
dépendance Windows obligatoire. Les chemins Windows réservés, flux ADS,
jonctions et traversées sont refusés dans le workspace.

Sur Linux, Bubblewrap est sélectionné s'il est installé ; le probe réel
doit réussir. Installer bubblewrap, python3 et util-linux côté OS pour
l'exécution isolée (voir isolated_execution.md). Sur Windows natif, le
sandbox de code généré n'est pas qualifié : refus explicite, même pour le
mode demo POSIX. Aucun affaiblissement de l'isolation pour annoncer une
compatibilité fictive. Pour conserver le sandbox Linux, lancer l'installateur
Linux dans une distribution Linux/WSL avec interface graphique et namespaces
supportés ; ce parcours WSL n'est pas qualifié par la recette Windows native.
OCR nécessite Tesseract système ; Git et outils OS externes restent optionnels.

## Développement

Depuis un checkout Git avec Python 3.12, Tk et uv :

    python -m pip install -r scripts/installer/requirements-build.txt
    python scripts/installer/manager.py
    python scripts/installer/build.py

Le build utilise le HEAD commité (git archive), pas les modifications locales
non commitées. Les builds natifs doivent tourner sur chaque OS/architecture.
Le workflow teste le moteur de gestion, le GUI et le paquet, et une recette
d'installation complète du moteur de gestion avec PostgreSQL, arrêt/redémarrage,
réparation et désinstallation. Les trois recettes natives s'exécutent sur les
modifications de l'installateur, des migrations et des frontières de
compatibilité ; déclencher manuellement Desktop installers pour construire
les paquets d'un autre commit. Aucun appel de fournisseur payant. 
Si Docker ne répond plus, la désinstallation retire quand même l'environnement
privé, signale le nettoyage Docker incomplet et conserve le marqueur et les
données pour une reprise. Un volume durable manquant n'est pas remplacé par
une nouvelle base vide.
