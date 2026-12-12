# Reprise durable du banc de mesure

Après la campagne du 12 décembre : 13/312 paires OpenAI, arrêt au plafond
estimé ; 217/234 paires Ollama rapportées avant coupure SSH. Aucun nouvel
appel payant lors du développement.

## Utilisation

Le fichier JSONL est l'état durable. tmux est seulement un superviseur de
terminal ; sa disparition ne supprime pas les paires déjà journalisées.
Ne pas relancer un ancien processus qui écrit encore : les versions
antérieures ne prennent pas le verrou coopératif.

    dm evals status campaign-v3-ollama.jsonl
    dm evals campaign --live --config campaign-ollama.json \
      --resume campaign-v3-ollama.jsonl --tmux ollama-v3

La reprise reprend les paramètres expérimentaux originaux (série, répétitions,
sortie, contexte). Les plafonds globaux d'appels et de budget sont cumulés,
peuvent être explicitement modifiés ; le délai est renouvelé par invocation.
Un appel potentiellement parti mais sans reçu final bloque la reprise par
défaut. Après examen, on peut autoriser explicitement une nouvelle tentative :

    dm evals campaign --live --config campaign-ollama.json \
      --resume campaign-v3-ollama.jsonl --retry-uncertain --tmux ollama-v3

L'ancien appel reste réservé : pas de garantie exactement-une-fois de l'API.
On conserve les paires enregistrées, même les échecs (mesures distinctes),
et le bras terminé d'une paire inachevée. Un nouveau refus du garde budgétaire
ne produit pas une fausse paire terminée. L'option ne relance pas une paire
déjà enregistrée comme inéligible dans un ancien rapport.

Le lancement affiche la commande tmux -L ... attach -t ... ; Ctrl+B puis D
détache. Un nouveau serveur tmux dédié hérite des clés déjà exportées dans
l'environnement, sans les placer dans la ligne de commande. Pour récupérer
après crash, relancer la même commande --resume lorsque le processus est
arrêté. Si la session existe encore, s'y rattacher plutôt que lancer un doublon.

## Budget

Réservation avant envoi inchangée. Après un bras entièrement terminé, les
reçus normalisés OpenAI / Ollama Cloud complets, mesurés et liés aux appels
permettent de restituer la réserve non consommée. On conserve le maximum du
tarif normalisé et du tarif opérateur appliqué aux compteurs, sans décote
cache. Les tokens de réflexion peuvent être surcomptés conservatoirement
si le compteur ne précise pas leur inclusion. Les coûts inconnus, bras
échoués et appels sans reçu conservent leur réservation. Les autres
fournisseurs conservent leur réserve maximale. Reconstitution à partir des
reçus historiques, y compris schéma 1, jamais à partir d'une supposition de
gratuité. Le plafond de facturation fournisseur n'est toujours pas garanti.
L'ordre de campagne alterne les modèles par cas ; ce n'est pas un budget
réservé égal par fournisseur. Les plafonds de génération ne sont pas modifiés
à la reprise pour préserver la comparabilité.

## Intégrité

Verrou POSIX non bloquant, journal append-only synchronisé ; seule une
dernière ligne déchirée sans newline peut être conservée dans un fichier
.torn-* et tronquée. Les lignes intermédiaires corrompues sont refusées.
Identité des séries, cas, paramètres, modèles, tarifs, routes matérialisées,
empreintes et clés d'identité de bras/paires vérifiées. Les journaux anciens
n'attestent pas l'URL de cibles personnalisées jamais matérialisées :
leur reprise est refusée. Les rapports complets ne déclenchent aucun appel
supplémentaire. Une reprise enregistre la nouvelle empreinte du runner ;
elle n'est pas une preuve d'identité binaire avec une version antérieure.

Tests hors ligne : préfixe ancien, bras réutilisé, ligne déchirée,
reprise explicite d'appel incertain, réconciliation des reçus, réservation
suivante effectivement admise/refusée, exclusion d'un deuxième écrivain,
SIGKILL du processus après réservation durable, et commande tmux sans
interpolation shell. La CI Linux exige également un lancement réel d'une
fixture dans tmux. Les factures et les fournisseurs live restent à
qualifier sur le serveur. Une perte du disque du VPS ou
une corruption intermédiaire exige une sauvegarde externe.
