# Lot C — Fiabilité du harnais cognitif

Base : main 005e81624eb994929f9788e751dab9704091eb1b, après PR 63. Aucun nouveau schéma SQL.

## Contrats des outils
- JSON Schema Draft 2020-12 au registre et à l'invocation, entrées et sorties de succès. Validation des structures imbriquées, bornes, enums, références internes, formats connus. Pas de résolution de références distantes/fichiers. Refus du JSON non fini.
- Le handler absent n'est plus un succès de simulation. Une sortie invalide après effet potentiel laisse le reçu à réconcilier ; pas de répétition automatique d'un effet.
- Les schémas existants restent la limite du contrat : un schéma vide n'impose pas de champs métier. Pas de prétention à une validation sémantique du résultat.

## Recherche
- Recherche publique par défaut ; absence de réseau, moteur indisponible et zéro résultat distingués. Pas de repli sur le corpus statique.
- Corpus personnel uniquement sur choix explicite, à partir des sources admises dans le run. Reread et citation revérifient identité, périmètre, digest, révocation. Deep research public distinct du parcours d'analyse documentaire.
- Fixtures explicites dans les tests, marquées stub, non citables via les outils du chat. Les anciennes preuves synthétiques sont refusées sur les chemins de relecture/citation concernés. La bibliothèque de recherche garde son API directe de démonstration.
- Une citation atteste la présence d'un extrait, pas la véracité ni l'implication logique.

## Post-traitement
Les phases presentation, memory, compaction ont un état dans le checkpoint existant : pending, running, done, skipped, skipped_budget, failed, uncertain. L'intention est durable avant appel ; une phase running retrouvée après interruption est incertaine et n'est pas rejouée. Les phases pending peuvent être poursuivies. Les conversations temporaires n'ont pas de plan reprenable. Les anciens runs sans plan ne sont pas convertis implicitement.

GET /runs/{run_id}/postprocess : statut, propriétaire seulement, sans déclenchement.
POST /runs/{run_id}/postprocess : reprise explicite des phases en attente/incertaines d'un run COMPLETE disposant d'un plan. La phase interrompue passe à uncertain, non rejouée. Pas de réouverture de la réponse principale. Pas de scheduler de reprise automatique ni nouveau bouton UI dans ce lot. Les écritures sont vérifiées par la politique active ; la compaction ne publie pas un résumé si les messages ou la version changent pendant l'inférence. Un fallback transcript n'est plus un résumé réussi.

## Budgets et télémétrie
DM_MAX_AUX_CALLS : 16 par défaut, borné 0..128. Le plafond admis au lancement ne peut pas être relevé en cours de run. Avant tout appel aux du CallPort rattaché à un run : contrôle du bail, du contexte, délai, annulation, plafond et estimation coût/tokens. Journal run.aux_reserved avant envoi ; estimation conservatrice débitée du budget, pas de remboursement automatique, surplus observé débité. Le budget réservé et le coût observé restent distincts. run.aux_denied expose la cause. Les mocks restent gratuits ; Ollama a un tarif logiciel nul, non une mesure de facture. Un tarif distant inconnu refuse l'auxiliaire. La tarification des packs et les tokenisations estimées ne constituent pas une garantie de facture réelle. Les appels sans run_id (ex. test de connexion) ne relèvent pas de ce plafond ; les appels principaux et embeddings ne bénéficient pas d'une réservation monétaire générale nouvelle.
- CallPort enregistre un reçu d'échec pour EOF/fermeture de stream sans terminal, une fois ; défaillance du journal non masquée. Dimensions d'embedding séparées des tokens, coût inconnu != zéro. Pack Gemini issu du constructeur canonique.
- Le décompte postprocess provient du journal de ce run, non de l'ensemble des conversations du serveur.

## Qualification
```bash
pip install -e ".[dev]"
python -m pytest -q tests/test_consolidation_c_core.py tests/test_consolidation_c_integration.py
```
22 cas isolés réussis sous Python 3.13.5 avec les blobs exacts schema_validate.py, postprocess_state.py, domain/errors.py et test_consolidation_c_core.py (empreintes git vérifiées). 11 cas d'intégration supplémentaires écrits, non exécutés dans le conteneur : accès réseau GitHub indisponible, pas de checkout complet ni PostgreSQL. Aucun appel payant. La suite intégrale, les reprises PostgreSQL et les transports réels restent à qualifier avant validation.
