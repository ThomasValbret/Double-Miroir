# Correction des usages et coûts — décembre 2026

Les traces GLM ne démontrent pas une alternance d'appels gratuits et payants:
les compteurs sont absents sur les trois. Le pack générique ne demande pas
stream_options car certains endpoints le refusent; OpenRouter possède une
extension documentée usage.include et usage.cost (https://openrouter.ai/support
et https://openrouter.ai/blog/tutorials/llm-cost-per-customer/).
Activation uniquement sur les hôtes HTTPS officiels OpenRouter; autres
compatibles inchangés. Consommation des trames SSE usage-only, zéro fournisseur
explicite préservé, aucune interprétation du champ cost d'un autre endpoint.
Un montant fournisseur déclaré n'est pas une facture vérifiée. Prix génériques
restent indicatifs, cache non décoté sans tarif spécifique, compteurs partiels
ne valent pas un coût complet.

Le chemin direct est soumis au même contrôle pré-envoi que les chemins
délégués. Le port journalise une réservation locale (entrée estimée + plafond
sortie) avant émission; la conserve si usage inconnu/échec/interruption; règle
le coût connu d'un appel principal complet sans double charge dans run.usage.
L'inspecteur lit les reçus du port, y compris les tentatives non terminées;
sépare sous-total connu, coût fournisseur déclaré, budget engagé et inconnus.
Le plafond de sortie n'est plus nommé sortie effective. Les données historiques
inconnues restent inconnues; aucune reconstruction inventée.

Limites : réservations basées sur le tarif indicatif du pack et une estimation
de tokens, non une garantie de facturation distante; aucun appel réel ni accès
au compte de facturation pour cette correction. Les contrôles et reçus de
l'auxiliaire existants sont conservés. Une tarification par modèle/connexion
et une réconciliation avec facturation fournisseur restent à qualifier.

Revision: the original trace does not establish an OpenRouter endpoint, and
AllRouter and OpenRouter must not be conflated. For a generic compatible
endpoint confirmed to support the standard stream option, an operator may
set DM_OPENAI_COMPAT_USAGE_ENDPOINTS to a comma-separated list of exact
base URLs; no credentials or query strings, no automatic inference retry.
This is opt-in and does not infer a provider contract from the model name.
Conversation totals now separate the declared-provider subtotal, tariff
estimates and unknowns; old records remain incomplete. Tests include
refusal before sending an unaffordable main call and rejection of an empty
token placeholder as proof of a free request.

CI first run and explicit retry (47598189963 and 47598189866) failed
before any job steps, with unavailable job logs. Infrastructure cause
suspected but not established; tests not qualified until an actual run.
