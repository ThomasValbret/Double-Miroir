"""Opt-in combinatorial benchmarks; exact objective oracles, no LLM judge.

The prompt contains the whole problem, never the oracle result. Instances
are fixed for comparability, and small enough for independent enumeration.
"""
from itertools import combinations, permutations


def _case(ident, category, prompt, expected):
    return {"id": ident, "category": category, "prompt": prompt,
            "kind": "exact", "expected": str(expected)}


ITEMS = ((6, 3, 11), (4, 5, 12), (3, 2, 8), (8, 2, 15),
         (5, 6, 16), (2, 4, 9), (7, 3, 14), (3, 5, 10),
         (4, 1, 7), (1, 3, 6), (6, 4, 13), (2, 2, 5))
MATRIX = ((9, 2, 7, 8, 6, 4), (6, 4, 3, 7, 5, 8),
          (5, 8, 1, 8, 3, 6), (7, 6, 9, 4, 2, 5),
          (8, 5, 2, 9, 6, 3), (4, 7, 6, 3, 8, 2))
ROUTES = ((0, 7, 2, 9, 6, 8, 4), (5, 0, 8, 3, 4, 9, 6),
          (7, 4, 0, 6, 3, 5, 8), (8, 3, 7, 0, 5, 2, 6),
          (6, 8, 4, 7, 0, 3, 5), (9, 5, 2, 6, 8, 0, 4),
          (4, 6, 9, 5, 2, 7, 0))


def knapsack_oracle():
    scores = []
    for mask in range(1 << len(ITEMS)):
        chosen = {i for i in range(len(ITEMS)) if mask & (1 << i)}
        if {0, 5} <= chosen or (2 in chosen and 6 not in chosen):
            continue
        if sum(ITEMS[i][0] for i in chosen) > 20 or sum(ITEMS[i][1] for i in chosen) > 16:
            continue
        scores.append(sum(ITEMS[i][2] for i in chosen))
    return max(scores)


def assignment_oracle():
    return min(sum(MATRIX[i][j] for i, j in enumerate(p))
               for p in permutations(range(6))
               if p[0] != 1 and p[4] != 3 and abs(p[1] - p[2]) == 1
               and p[5] > p[3])


def route_oracle():
    return min(sum(ROUTES[a][b] for a, b in zip((0,) + p, p + (0,)))
               for p in permutations(range(1, 7))
               if p.index(1) < p.index(4) and p.index(6) < p.index(3)
               and p.index(2) != 0)


def count_oracle():
    return sum(1 for chosen in combinations(range(1, 13), 5)
               if len(set(chosen) & {1, 2, 3, 4}) == 2
               and sum(chosen) % 3 == 0
               and not any((i % 12) + 1 in chosen for i in chosen)
               and (7 not in chosen or 10 in chosen))


def complex_cases():
    item_text = "; ".join(f"{chr(65+i)}={w},{v},{p}"
                          for i, (w, v, p) in enumerate(ITEMS))
    matrix_text = "; ".join(",".join(map(str, row)) for row in MATRIX)
    route_text = "; ".join(",".join(map(str, row)) for row in ROUTES)
    return [
        (_case("complex.knapsack", "cognition",
               "Analyse contradictoire, raisonnement approfondi : maximise le profit total "
               "d'un sous-ensemble des objets suivants (poids, volume, profit) : "
               + item_text + ". Poids total <=20, volume <=16, A et F incompatibles, "
               "C exige G. Chaque objet au plus une fois. Réponds uniquement par le profit maximal entier.",
               knapsack_oracle()), "plain", "cognitive"),
        (_case("complex.assignment", "cognition",
               "Analyse contradictoire, raisonnement approfondi : six agents A à F, "
               "six postes numérotés 1 à 6, une bijection. Matrice des coûts par ligne A à F : "
               + matrix_text + ". A ne peut pas avoir le poste 2, E pas le poste 4, "
               "les postes de B et C doivent être consécutifs, le numéro de F est supérieur à celui de D. "
               "Minimise la somme des coûts. Réponds uniquement par le minimum entier.",
               assignment_oracle()), "plain", "cognitive"),
        (_case("complex.route", "delegation",
               "Délègue une critique de la solution de cette optimisation : parcours fermé "
               "partant de 0, visitant exactement une fois chacun des sommets 1 à 6, puis revenant à 0. "
               "Matrice des coûts orientés, lignes et colonnes 0 à 6 : " + route_text +
               ". Le sommet 1 précède 4, le sommet 6 précède 3, et le premier sommet après 0 "
               "ne peut pas être 2. Réponds uniquement par le coût total minimal entier.",
               route_oracle()), "plain", "delegate"),
        (_case("complex.count", "delegation",
               "Délègue une vérification indépendante : combien de sous-ensembles de 5 éléments "
               "de {1,...,12} contiennent exactement 2 éléments de {1,2,3,4}, ont une somme "
               "divisible par 3, ne contiennent aucune paire de voisins sur le cycle "
               "(y compris 12 et 1), et contiennent 10 chaque fois qu'ils contiennent 7 ? "
               "Réponds uniquement par le nombre entier.",
               count_oracle()), "plain", "delegate"),
    ]
