# P1-B — Continuation de recherche et sélection de séries

Base main 0d27b3d. La campagne du 11 décembre (b77e507) a révélé
des refus max_chars, des boucles d'outils incomplètes et des citations
non vérifiées, notamment sur GLM 5.3 Flash.

## Correctifs

- research.evidence annonce explicitement son argument max_chars : entier
  JSON, facultatif, borné 1..8000. La normalisation native accepte uniquement
  la représentation décimale canonique d'un entier dans cette plage.
  Le validateur strict et les contrôles d'identité restent en place.
  Aucun autre argument ni outil d'effet ne bénéficie de cette coercition.
- Le plafond est un total de caractères d'extraits, pas un plafond par span.
  La coupure est indiquée. La citation doit utiliser le span effectivement
  exposé et sa citation textuelle exacte.
- Le contexte annonce l'intersection réellement autorisée, y compris les
  variantes d'ablation. Pas de schéma de recherche dans le bras sans outils.
  Le fallback historique des tours ordinaires full reste le contrôle P1-A.
- Contrat recherche ciblé : ne pas redemander les états terminaux, relire
  uniquement les spans nécessaires, utiliser les marqueurs effectivement
  délivrés par evidence.cite, respecter le format demandé. Le contrôle
  d'association claim/marker et l'ACL ne sont pas affaiblis.
- Avant un appel natif outillé de recherche, le moteur estime une réserve
  pour un appel supplémentaire de synthèse. Si la réserve n'est pas
  disponible, il passe à la synthèse sans outils (dans le budget existant).
  L'estimation ne garantit pas la taille des futures observations.
- Si une série de demandes d'outils dépasse la limite, le lot entier est
  refusé avant exécution. Pour la recherche seulement, une tentative finale
  sans outils utilise les observations précédentes; le résultat reste limité.
  Pas de faux résultat, pas de dépassement de budget, pas de réexécution d'effet.
- La dernière génération sans outils reçoit une consigne explicite de
  restitution; les paires natives déjà exécutées restent intactes.
  Détection de répétitions sur les lectures research.evidence/status.

## Switches CLI

    dm evals campaign --list-series

Le catalogue donne les identifiants stables, les catégories et les deux bras.
--stages est le switch grossier, --series filtre précisément le corpus.
Un sélecteur est un nom de phase ou stage:case_id. Si --stages est absent,
--series peut sélectionner context sans devoir activer explicitement la phase.
Les sélecteurs inconnus, dupliqués ou exclus par --stages sont refusés avant
les appels. Le plan et son empreinte contiennent la sélection exacte.

    dm evals campaign --plan --series research:research.tools research:research.planner --repeats 3

    dm evals campaign --series research:research.tools --repeats 1 --report research-fixture.jsonl

    dm evals campaign --series context:fr.arithmetic --repeats 1 --report context-check.jsonl

La campagne live reste volontaire et exige clé/config, plafond d'appels,
budget et --live. Aucune campagne payante exécutée lors de ce développement.
Les résultats fixture ne qualifient ni les fournisseurs réels ni le web réel.
Le rapprochement sémantique affirmation/preuve, les limites spécifiques
des transports et l'évaluation de qualité ouverte restent à qualifier.
