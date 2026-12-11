# P0 — Corrections issues de la campagne live du 11 décembre 2026

Base main b87657e, preuves : branche lot/campagne-2026-12-11, b77e507,
lot/journaux/JOURNAL.md §30, lot/rapports et lot/prompts-reponses.
Aucune copie des rapports volumineux ou des traces personnelles dans main.

## Transport

Le journal décrit trois refus HTTP pour gpt-6-luna : max_tokens,
temperature=0, outils avec un effort différent de none. Le pack reconnaît
la famille gpt-6 pour les champs max_completion_tokens et sans température.
La règle outillée est limitée au modèle gpt-6-luna (et éventuel suffixe de date),
et s'applique même quand l'effort automatique a produit medium. La mesure
du corps et l'adaptateur appliquent le même ajustement. Les options du run
restent intactes, un appel sans outils conserve son effort natif. Limite :
le choix de l'effort natif pour un appel avec outils Luna est contraint
par Chat Completions ; il n'y a pas de bascule implicite vers Responses.
Les autres familles gpt-6 ne sont pas qualifiées live par ce lot.
La sélection dynamique sur une connexion OpenAI/AllModels/Ollama Cloud
reconstruit le pack du modèle choisi (capacité et réservation), y compris
sans connexion enregistrée dans le registre. Aucun secret changé.

La documentation officielle Ollama
https://docs.ollama.com/api/openai-compatibility (11 décembre 2026)
annonce stream_options.include_usage. Le pack distant le demande
désormais. Les frames finales sans choices sont déjà prises en charge.
Un reçu absent reste inconnu, sans nouvelle requête ni estimation fictive.

## Comptabilité

Tarifs standard texte OpenAI (snapshot 2026-12-11) :
https://developers.openai.com/api/docs/pricing .
Entrée et sortie sont distinctes et sélectionnées sur l'identité exacte.
Cache facturé au tarif plein par prudence, pas de tarif inventé pour un
modèle inconnu, pas de coût lorsque le reçu ne permet pas une estimation.
La réservation utilise le maximum des deux tarifs pour les modèles connus.
Pour les modèles inconnus, le comportement d'admission historique demeure
(forfait de réservation non qualifié) ; la télémétrie ne le transforme plus
en coût réel. Autres fournisseurs : tarification historique, Ollama Cloud
et AllModels conservent leurs traitements spécifiques. La réflexion dans
completion_tokens_details est incluse dans la sortie pour les dialectes
OpenAI/Ollama/AllModels ; une valeur mesurée à zéro reste zéro.
Pas de promesse de facturation réelle, ni de remise cache/tiers de service.
Les anciens rapports ne sont pas réécrits.

## Contrat de restitution

Le squelette n'impose plus Markdown. Le format demandé explicitement
prime sur les habitudes de présentation, sans affaiblir la véracité ou les
règles d'autorité. Le pack OpenAI cesse de prescrire Markdown ; le prompt
principal est versionné 9.1.3. Pas de post-traitement qui transforme
artificiellement une mauvaise réponse en réussite au benchmark.

## Preuves et reste

Les tests offline vérifient le corps réellement construit et sa mesure,
la réception d'usage SSE (ou absence), les taux d'entrée/sortie distincts,
le non-double-comptage et les instructions de format. Pas d'appel payant.
Une nouvelle campagne live reste nécessaire pour prouver le gain de
conformité et les compteurs réels. Le chemin Responses natif, la couverture
de tarifs personnalisés, la séparation du score contenu/format,
la réduction adaptative du socle système et la réparation de la
recherche/continuation restent les prochains lots.
