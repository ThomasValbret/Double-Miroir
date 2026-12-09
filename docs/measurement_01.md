# M-01 — Mesure appariée, socle expérimental

Base main ce7f81a, PR #71 fusionnée. Le banc précédent teste surtout des mots-clés,
la parité de transports et des réponses mock. Ne pas les supprimer : ils gardent
une fonction de régression. Ce lot ajoute un instrument, pas un score de qualité
réelle.

## Exécuter depuis le checkout

    python -m pip install -e ".[dev]"
    python -m evals.paired --report paired-fixture.json
    python -m evals.paired --missing-usage --report paired-unknown.json
    pytest -q tests/test_paired_measurement.py

Les rapports doivent être nouveaux. Le CLI n'accepte aucune clé ni URL externe ;
il crée un environnement de données temporaire, sans DSN ni secrets hérités.
Aucune inférence payante. Les réponses et les compteurs d'usage sont scriptés :
ils ne mesurent ni intelligence, ni tokenizer, ni facture, ni latence réseau
réelle. Le service de chat et l'adaptateur HTTP streaming, eux, sont réels.

## Protocole

Huit tâches synthétiques FR/EN (calcul, prémisse fausse, extraction, absence
d'information, contraintes, données non fiables). Oracle déterministe : réponse
exacte ou JSON strict, types, clés dupliquées et texte parasite contrôlés.
Ce ne sont pas des évaluations de qualité rédactionnelle ouverte.

Même endpoint local, même identité de modèle, même prompt utilisateur, streaming,
température 0, plafond 256. A = adaptateur brut sans système ni outils ;
B = admission et cycle de ConversationService. Profil neuf pour chaque cas,
ordre AB/BA alterné. Auxiliaires, écriture mémoire, délégation et planification
de recherche désactivés : profil de mesure de la surcharge de base, pas le
harnais complet. Budget B borné à 0,10 USD estimés et 24 étapes ; aucun débit
réel. La comparaison observe les paramètres des requêtes HTTP réellement reçues.
Une différence de température/plafond/modèle, des appels multiples ou l'absence
de reçu rendent la paire inéligible au score comparatif.

Reçu JSON : révision, état dirty, empreintes du runner et du corpus, cas,
ordre, réponses, score, statut terminal, temps mural jusqu'à la fin, premier
texte visible, appels et leurs sources de coût, compteurs inconnus, empreintes
et taille des corps réellement reçus, estimations d'assemblage du harnais.
Aucun corps de requête brut, aucun secret. Les coûts partiels ne sont pas
transformés en zéros ; les appels échoués restent comptés. Agrégation appariée
sur seules paires éligibles, résultats par catégorie, dénominateurs et échecs
séparés. Pour chaque métrique (temps, premier texte, tokens, coût, taille du
corps, appels), moyennes A/B et delta uniquement sur les paires renseignées,
avec couverture et inconnus. Pas d'inférence statistique sur huit exemples.
Le job unit de la CI exécute les deux suites intégrales et publie les reçus
JSON dans l'artefact paired-measurement-fixture. Une panne reste un échec CI. Les mesures de wall/TTFT sont des mesures locales
du parcours, non des performances comparées de modèles réels.

## Suite

M-02 : exécution live volontaire avec un modèle/route identiques, budget global
explicite, plafonds de requêtes et durée, clé isolée, pas de données personnelles,
reçus vérifiables et répétitions contrebalancées. La mesure doit distinguer
budget égal et ressources réelles consommées. M-03 : corpus de contexte/mémoire
avec contrefactuels et sentinelles d'isolement, précision/rappel, qualité du
résultat et coûts marginaux. M-04 : ablations ReAct, recherche et critique,
preuves externes et vérification de citations, tâches ouvertes jugées en aveugle.
Aucune supériorité du harnais n'est revendiquée sans ces expériences.
