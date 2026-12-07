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
du PATH. Le paquet embarque le code, les migrations, les recettes sandbox, les évaluations et la licence du commit, pas les clés, la base ou les fichiers .env. Le runtime installe un wheel non éditable ; les ressources sont accessibles sans dépôt Git. Les dépendances sont résolues lors de l’installation et ne sont pas encore verrouillées intégralement pour les trois plateformes.

La persistance est obligatoire. Trois modes :

| Mode | Installation | Contraintes |
|---|---|---|
| Docker (défaut) | Moteur existant ou installation automatique autorisée, image PostgreSQL 16/pgvector | Docker local, conteneurs Linux sous Windows |
| Privé sans Docker | PostgreSQL 16 et bibliothèques via Pixi embarqué, canal conda-forge | Aucun moteur de conteneur, hyperviseur, sudo ni UAC ; architecture Windows x64, Linux x64/ARM64 |
| Externe | Base PostgreSQL existante, dédiée | Identifiants et connexion fournis ; la base n'est jamais supprimée |

### Installation automatisée de Docker

Le bouton Installer Docker / WSL et le parcours Installer demandent un
consentement distinct pour modifier le système. Sans consentement, Docker
doit déjà fonctionner. Sous Windows, WinGet installe le paquet exact
Docker.DockerDesktop depuis la source winget ; si WSL moderne manque,
wsl --install --no-distribution est proposé via UAC. Le gestionnaire
démarre Desktop, vérifie le moteur Linux et ne change pas le contexte.
L'utilisateur doit accepter les conditions Docker, valider UAC, redémarrer
si nécessaire et activer la virtualisation dans le firmware si elle manque.
Pas de redémarrage forcé, de contournement de licence ou d'installation
automatique d'une distribution WSL.

Sous Linux, installation du paquet signé de la distribution (docker.io
sur Debian/Ubuntu, moby-engine sur Fedora, docker sur Arch/openSUSE),
avec sudo/polkit ou un terminal système. Pas de curl | sh, de dépôt ajouté,
de désinstallation de moteurs concurrents, ni de permission mondiale sur
le socket. L'accès au groupe docker est une opération séparée, explicitement
confirmée : elle équivaut à des privilèges root et peut exiger une nouvelle
session. Sur Crostini ou système sans accès au moteur, préférer le mode privé.

### Secours sans Docker

Le paquet contient Pixi. Ce mode résout PostgreSQL 16.* depuis conda-forge
dans pg-runtime et utilise des caches dédiés ; il initialise un cluster
privé sous pg-data, avec mot de passe SCRAM généré, port local réservé à
l'instance, écoute 127.0.0.1 seulement. Les clients de ce cluster privé
utilisent explicitement gssencmode=disable (SCRAM local, pas de négociation
Kerberos ni de processus auxiliaire de cache de tickets). Les connexions
externes conservent leurs paramètres. pgvector n'est pas garanti dans
ce mode ; les fonctions PostgreSQL sans extension restent disponibles.
Le gestionnaire vérifie l'identifiant système du cluster, l'identité du
postmaster et celle du serveur SQL avant de migrer. Il ne réinitialise pas
un cluster incomplet ou perdu. Ni service système PostgreSQL ni instance
tierce ne sont adoptés.

**Limitation PostgreSQL 16 natif sous Windows :** le chemin complet du
dossier d'installation doit être ASCII (espaces autorisés). Les chemins
contenant des caractères accentués ou d'autres caractères non ASCII
peuvent échouer dans initdb et son bootstrap, y compris via le chemin du
runtime ou du fichier de mot de passe. Le gestionnaire refuse ce parcours
avant provisionnement du runtime et toute intention de création du cluster.
Choisir un dossier privé ASCII accessible au compte courant, ou un mode
Docker/externe. Ne pas déplacer un cluster existant sans sauvegarde et
procédure explicite. Voir [rapport PostgreSQL sur les chemins Windows](https://www.postgresql.org/message-id/16926-e4ef345545d185ab%40postgresql.org).
La recette Windows native vérifie ce refus puis réalise le cycle complet
dans un chemin ASCII avec espaces ; les autres parcours conservent le
témoin Unicode.

Le secours automatique Docker → privé requiert un consentement préalable,
et ne s'exécute qu'avant tout volume/cluster potentiellement créé ou toute
migration. Le téléchargement de l'image Docker précède la création du volume.
Si une panne survient après cette frontière, conserver la base, réparer
Docker ou organiser une migration explicite : aucun démarrage sur une base
vide, aucun repli en mémoire. Un paquet plus récent peut reprendre une
installation interrompue seulement avant cette frontière.

Pour le mode externe, l'URI distante doit imposer sslmode=verify-full ; la
CA doit être accessible au client libpq. Les paramètres ambigus sont refusés.
Les migrations modifient la base dédiée après confirmation. Aucune base
externe n'est supprimée.

Références : [Docker Windows](https://docs.docker.com/desktop/setup/install/windows-install/),
[WSL](https://learn.microsoft.com/windows/wsl/install),
[Docker Linux et groupe docker](https://docs.docker.com/engine/install/linux-postinstall/),
[PostgreSQL conda-forge](https://anaconda.org/conda-forge/postgresql),
[Pixi](https://pixi.sh/latest/).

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
  La mise à niveau de version est une opération distincte (voir ci-dessous). Le changement de moteur ou de version majeure PostgreSQL reste manuel.
- Désinstaller : arrête le serveur et sa base privée, supprime le conteneur
  identifié par les labels d'installation ou l'environnement PostgreSQL
  privé et ses caches, le code, CPython privé, venv et caches uv.
  Conserve le volume ou pg-data, objets, clés et configuration pour réinstallation.
- Purge totale : confirmation textuelle EFFACER, supprime aussi le volume
  ou cluster appartenant à l'installation et les données locales. Ne touche jamais les
  données externes, sauvegardes de mise à niveau, Docker système, images potentiellement partagées,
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

Depuis un checkout Git avec Python 3.12, Tk, uv et Pixi (v0.66.0) disponibles :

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
une nouvelle base vide. Le mode privé fait l'objet d'une recette réelle
sur chaque plateforme, avec contrôle du même identifiant système et de la
conversation après réparation/réinstallation. Les commandes d'élévation
sont testées sans modifier les droits des runners. L'installation
effective de Docker Desktop/WSL2 et les boîtes de dialogue UAC nécessitent
une machine Windows interactive compatible ; elles ne sont pas prouvées
par un test Windows hébergé sans hyperviseur imbriqué.

## Mode sans interface graphique (lot 27)

Le paquet `Double-Miroir-Console-<plateforme>` est un exécutable natif avec stdin/stdout, distinct du GUI Windows. Il n'importe pas Tk. Au besoin, depuis les sources, `python scripts/installer/console_entry.py --root <dossier>` (ou `manager.py --no-gui`) utilise le même gestionnaire. `/install`, `/start`, `/chat`, `/doctor`, `/repair`, `/docker`, `/config`, `/stop`, `/kill`, `/uninstall` et `/purge` pilotent le même environnement. Les mots de passe et URI de base sont saisis sans écho. `/chat` ouvre le client HTTP authentifié, sans navigateur. Pour un serveur existant : `dm tui --url https://127.0.0.1:8443 --ca <dossier>/data/cert.pem`.

Le TUI conserve la session en mémoire uniquement ; les conversations et réglages persistants sont ceux du serveur. `/new`, `/threads`, `/open`, `/projects`, `/project`, `/history`, `/model`, `/config`, `/connect`, `/multichat`, `/attach`, `/files`, `/download`, `/exec`, `/status`, `/inspect`, `/follow`, `/cancel`, `/recover`, `/adopt` et `/paste` sont disponibles. Voir `/help` pour les arguments. Les fichiers de configuration JSON sont envoyés via les endpoints révisionnés ; /config scope edit ou set CLÉ VALEUR_JSON et /multichat edit proposent aussi des réglages directs en terminal. Les artefacts binaires utilisent une réponse octets dédiée (pas une conversion UTF-8). Les fichiers médias sont des pièces jointes ou des artefacts téléchargés (SHA-256 vérifié, aucun écrasement) ; aucune sortie image/audio directe, aucun micro ni synthèse vocale interactive. Le TUI ne fabrique pas d'exécution locale de code : `/exec` exige une version/empreinte validée et le sandbox serveur. Ctrl-C quitte la lecture, pas le run. Un POST incertain ne sera pas rejoué automatiquement ; `/recover` et `/adopt` permettent une reprise explicite. Le suivi SSE passif reprend au curseur sans déclencher le moteur.

Points de contrôle : `logs/diagnostics.jsonl` journalise les phases et codes de sortie, délais, erreurs typées, SQLSTATE et causes libpq reconnues, sans arguments de commandes ni sorties brutes. Rotation à 2 Mio. `/doctor` affiche les derniers reçus. Les requêtes HTTP portent un X-Request-ID ; `/inspect` expose les reçus du run. Pas de diagnostic garanti pour une panne avant toute création de dossier, une coupure d'alimentation ou un disque plein. Les journaux serveur bruts peuvent contenir des informations privées : ne pas les partager sans examen.

La recette de trois tours est configurée dans le job Linux namespace execution : upload PNG valide, vision native du transport mock, code exécuté dans Bubblewrap produisant résultat texte et un PNG réel, publication et téléchargement vérifié octet par octet, troisième tour et contexte historique, persistance PostgreSQL. Le fournisseur d'images génératives existant reste un stub ; cette recette produit le PNG par calcul réel, pas par ce stub. La réponse du troisième tour est une réponse de fixture conditionnée par la présence effective du repère et du résultat dans le payload fournisseur. Un fournisseur mock ne qualifie pas la compréhension visuelle ni la qualité sémantique d'un modèle payant ; Windows natif conserve le refus explicite d'exécution non isolée.


### Mise à niveau explicite (lot D)

Depuis le **nouveau paquet**, choisir Mise à niveau dans le gestionnaire graphique
ou `/upgrade` dans le gestionnaire console. L'ancien runtime doit être complet ;
réparer d'abord avec son paquet d'origine si nécessaire. Arrêter le serveur.
Pour une base externe, elle doit rester dédiée et sans autre écrivain pendant
la sauvegarde et l'opération ; installer pg_dump/pg_restore de version compatible
dans PATH. Le mode privé utilise ses binaires PostgreSQL, Docker ses binaires internes.

Le gestionnaire vérifie l'historique SQL, la clé Fernet et l'identité logique
de la base, puis écrit un dossier privé `backup-<identifiant>` dans le dossier
d'installation : dump PostgreSQL au format custom, données locales (dont les clés),
marqueur d'installation, manifeste SHA-256. Le dump est contrôlé avec
`pg_restore --list` ; ce n'est pas un test de restauration intégrale.
La sauvegarde contient des secrets et des données personnelles en clair :
utiliser un dossier personnel protégé, ne pas la partager, prévoir un espace
disque suffisant et une copie de secours chiffrée hors machine.

Après validation de la sauvegarde, le marqueur interdit le démarrage et le
changement de paquet, le nouveau runtime est installé, l'identité logique
PostgreSQL recontrôlée, et les migrations manquantes appliquées en une transaction.
Les identités de comptes et la clé sont conservées. En cas d'interruption,
reprendre avec **exactement le même nouveau paquet** ; le dump n'est pas refait,
l'archive est revérifiée. Aucun retour arrière automatique, aucune restauration
automatique sur la base de production, aucun changement de moteur, aucune purge.
Une sauvegarde altérée interdit la reprise. Un changement de version majeure
de PostgreSQL nécessite une procédure séparée.

La purge de l'application conserve volontairement les dossiers de sauvegarde
et les données externes. Déplacer ou supprimer manuellement ces sauvegardes
seulement après vérification ; elles peuvent empêcher la réinstallation dans
un dossier désormais dépourvu de marqueur. Voir [qualification du lot D](consolidation-d-distribution.md).
