# P1-A — Sélection adaptative du socle d'instructions

Base main 06b6184. La campagne du 11 décembre (b77e507, branche
lot/campagne-2026-12-11) a mesuré environ 1 100 tokens entrants supplémentaires
sur les tâches élémentaires, sans gain de contenu démontré.

## Changement de production

Le même ConversationService, le même compilateur, les mêmes contrôles de
contexte, la même récupération mémoire et les mêmes budgets sont conservés.
Une décision déterministe (aucun appel LLM supplémentaire) est prise après
récupération des données et admission documentaire. Le profil compact
system.main.compact@9.1.1 est autorisé seulement pour un premier tour
ordinaire, sans dépendance (historique, mémoire rappelée, projet, instructions
personnelles, biographie, prompt personnalisé, pièce, corpus, artefact,
vision, mission, multi-chat, débat, preuve), sans outil annoncé ou demandé,
intention de réponse directe, sans effet, sans effort approfondi ni méthode
cognitive spécifique, texte non vide de 600 caractères maximum.
Les tours longs, complexes ou contextuels restent sur le profil complet.
La longueur est un garde-fou et ne constitue pas un estimateur de difficulté.

La politique, l'adaptation fournisseur et le contrat de restitution du
PromptPackage restent présents dans les deux profils. Le noyau compact
rappelle la véracité, le jugement indépendant, les limites d'autorité,
la non-invention de reçus et le format explicitement demandé. Le registre
de secours des outils search.cited/files.read (non autorisés sur ces tours)
n'est plus transmis dans le profil compact. Aucune modification du registre
effectif des outils. Le profil complet conserve volontairement l'ancien
socle comme contrôle expérimental.

Le mode est figé dans locked_inference au POST. Les anciens runs qui ne
possèdent pas ce champ utilisent full. Le manifeste et le reçu journalisé
portent la décision, sa raison, la version du template, l'empreinte et la
taille du squelette. L'inspecteur du contexte affiche ces métadonnées,
sans exposer les textes privés.

## Contrôle et CLI

Par défaut : adaptive. Retour explicite au comportement antérieur dans
l'environnement du serveur : DM_CONTEXT_PROMPT_MODE=full (redémarrage).
Les runs déjà admis ne changent pas de politique.

Qualification gratuite depuis le serveur :

    dm evals campaign --stages context --repeats 1 --output-limit 1024 --report context-fixture.jsonl
    dm evals report context-fixture.jsonl

Campagne live appariée (exemple, tarifs/config à vérifier) :

    dm evals campaign --live --config campaign.json --stages context --repeats 3 \
        --budget-usd 2 --max-calls 100 --output-limit 1024 --report context-live.jsonl

Huit paires par modèle/répétition. Chaque paire exécute deux fois le vrai
harnais : full puis adaptive, ou inversement. Même prompt, température,
identité du modèle, plafond, fournisseur, oracle. Les bras sont
contrebalancés. Les groupes consignent les profils réellement sélectionnés
et les mesures de taille HTTP, tokens et coût connus, latence, qualité
stricte et échecs. Le contrôle fixture exige les huit paires éligibles,
les deux profils effectivement activés et une réduction d'au moins 40 %
de la taille HTTP pour chaque paire. Cette réduction est une condition
de test, pas une mesure annoncée avant CI.

La campagne historique de 14 paires reste inchangée en nombre. Elle utilise
adaptive par défaut; --context-mode full restaure son ancienne politique.
Pour ajouter l'ablation à la campagne unique :

    dm evals campaign --stages paired memory cognition research context --repeats 1 --report all-fixture.jsonl

Les 22 paires ne sont pas 22 tâches indépendantes. Les scores fixture ne
démontrent pas la qualité d'un LLM réel. Les rapports historiques ne sont
pas modifiés. Le compact n'est pas encore étendu aux fils avec historique :
une mesure plus exigeante devra qualifier les suppressions conditionnelles
sur les tours dépendants. Les problèmes de boucles ReAct, citations,
tarifs inconnus, score contenu/format et corpus complexe restent distincts.
