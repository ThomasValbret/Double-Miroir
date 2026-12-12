# M-02 à M-04 — Campagne unique depuis le CLI serveur

Base PR #72 fusionnée (743898e). Ne pas lancer le benchmark depuis une session
du serveur HTTP : utiliser le CLI dans un processus dédié. La campagne utilise
les adaptateurs natifs et ConversationService, mais un compte et un répertoire
temporaires, sans accès à la DB, aux projets, mémoires, clés ou dossiers
de l'installation de production. Elle est utilisable avec la wheel. La CI d'installation non éditable exécute
la campagne hors du dépôt et vérifie les reçus de la mesure de base, des
passes cognitives et de la recherche.

## Qualification sans dépense

    dm evals campaign --plan --repeats 1
    dm evals campaign --repeats 1 --output-limit 1024 --report campaign-fixture.jsonl
    dm evals report campaign-fixture.jsonl

Le transport fixture est scripté. Les réponses et compteurs ne représentent pas
un LLM ou une facture. Les moteurs de contexte, mémoire, admission, exécution,
outils, délégation, planification et collecte de reçus sont réels.

## Campagne réelle (exemple, tarifs et modèles à vérifier par l'opérateur)

Créer un fichier campaign.json, sans aucune clé en clair :

    {
      "targets": [
        {
          "id": "allmodels-route",
          "provider": "allmodels",
          "model": "auteur/modele@fournisseur~0.5~2",
          "key_env": "ALLMODELS_API_KEY",
          "input_usd_per_million": 0.5,
          "output_usd_per_million": 2
        },
        {
          "id": "ollama-cloud",
          "provider": "ollama-cloud",
          "model": "gemma4:31b",
          "key_env": "OLLAMA_API_KEY",
          "input_usd_per_million": 0.14,
          "output_usd_per_million": 0.40
        }
      ]
    }

Remplacer auteur/modele@fournisseur par la route exacte découverte. Le suffixe
~entrée~sortie impose les plafonds AllModels. Fournir les variables d'environnement
par le gestionnaire de secrets du serveur, pas dans les arguments ou le dépôt.
Les tarifs sont des hypothèses de réservation explicitement saisies; pour les
autres fournisseurs, le harnais ne peut pas garantir la facturation.
OpenAI, Anthropic, Gemini, Mistral, OpenAI-compatible (base_url), Ollama local,
AllModels et Ollama Cloud utilisent les mêmes matérialisations que le chat.
Le budget fournisseur local peut refuser un modèle sans tarif qualifié.

    dm evals campaign --config campaign.json --plan --repeats 3
    dm evals campaign --live --config campaign.json --repeats 3 \
      --budget-usd 10 --max-calls 400 --deadline-seconds 7200 \
      --output-limit 8192 --report campaign-live.jsonl
    dm evals report campaign-live.jsonl

Les budgets/quantités ci-dessus ne sont que des exemples à ajuster. Les huit
tâches M-01 et six comparaisons supplémentaires font 14 paires par modèle et
répétition (28 bras). Les appels auxiliaires et suites ReAct augmentent le
nombre d'appels. --stages paired memory cognition research permet une sélection.
Aucun appel réel sans --live, fichier de config, budget et plafond de requêtes.
L'ordre des bras est alterné par cas et répétition. Les différents modèles sont
rapportés séparément. Pas de score global mélangeant des populations ou des
interventions distinctes.

## Mesures

- M-02 : modèle brut contre chat de base (auxiliaires désactivés), huit tâches
  exactes ou JSON strict, paramètres natifs comparés, tous les appels mesurés.
- M-03 : mémoire lexical/hybride locale, rappel/précision, correction, oubli,
  refus de réimportation, project/profile ACL, assemblage. Tests de réponse
  appariés avec mémoire de projet issue d'un autre fil activée/désactivée et
  document explicitement admis/non admis. Le score de récupération cible est
  distinct de l'abstention correcte lorsque l'information n'est pas accessible.
- M-04 : ablations auxiliaires plan+critique ensemble, délégation native/ReAct,
  recherche avec/sans outils, planificateur de recherche avec/sans. Même effort
  demandé et réglages natifs observés, chaque intervention comparée à son
  propre contrôle. Un mécanisme activé mais non utilisé reste visible.
- Recherche : corpus public synthétique fixe, injecté au niveau du moteur de
  recherche, requêtes, stop, couverture et reçus observés. Pas de mesure de
  qualité du web public ni de vérification sémantique des citations réelles.
- Reçu JSONL synchronisé avant chaque envoi, après chaque bras et paire, résumé
  final. Empreintes des corps HTTP, paramètres natifs, réponses synthétiques,
  sources de coûts, appels, contexte, temps, premier texte, scores stricts,
  dénominateurs et échecs. Aucun corps de requête brut, clé, URL secrète ou
  prompt de compte personnel. Aucun écrasement de rapport. Si interruption ou
  budget épuisé, résultat incomplet et code non nul; aucun rejeu automatique. La commande report compte les reçus effectivement
présents et signale les incohérences, y compris les rapports incomplets.

## Limites de l'autorisation budgétaire

Le transport injecté bloque les redirections, les routes/modèles inattendus,
les appels après plafond, les requêtes sans plafond de sortie, les réponses
démesurées et toute réservation qui dépasse le plafond global estimé. Il
réserve au tarif maximal déclaré sur octets UTF-8 + marge de cadrage et plafond
de sortie (+ thinking explicitement déclaré). Ce n'est pas un tokenizer exact,
ni un plafond de facturation fournisseur : coûts cachés, cache, réflexion,
tarifs modifiés ou dépassement fournisseur restent possibles. Plafond de
requêtes dur; durée contrôlée entre requêtes et chunks, délai réseau de 45 s
par opération, pas de garantie temps réel. Budget jamais remboursé sur reçu
absent/échec. Voir [reprise durable](campaign_durable_resume.md) pour la
réconciliation conservatrice des bras mesurés et la récupération via JSONL. Les appels du moteur réel passent par le transport injecté; les
embeddings restent locaux, les outils hors liste sont refusés. Pas de code
généré, de commandes système, de connecteurs personnels ni de web live.

Le test d'ablation du plan et de la critique est conjoint (pas encore séparé).
La mémoire SQL/pgvector durable, les modèles d'embedding neuronaux, la
compaction longue et la qualité ouverte évaluée en aveugle ne sont pas encore
qualifiés par cette campagne. Les tests existants de persistance et d'isolation
restent distincts. Aucune conclusion de supériorité ne doit être tirée de
fixtures ou de seules paires qui ont réussi; examiner dénominateurs et échecs.
