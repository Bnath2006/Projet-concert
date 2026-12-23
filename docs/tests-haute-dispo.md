# Tests du projet

## 1. Objectif

Ce document décrit les tests automatisés du projet et les tests de haute disponibilité exécutés sur Docker Compose.

Il distingue :

- les tests lancés avec `pytest`, qui vérifient des comportements ciblés du code ;
- le script `test/test_HA.py`, qui arrête temporairement des conteneurs pour vérifier huit scénarios de panne ;
- les scénarios de panne qui ne sont pas couverts par ce script.

Les résultats d'exécution sont consignés dans la section 7.

## 2. Précautions

Les tests de haute disponibilité arrêtent des services et peuvent interrompre des opérations en cours. Ils sont prévus pour un environnement de test, avec des données synthétiques et une sauvegarde vérifiée.

Le script `test/test_HA.py` exige l'option `--execute` pour autoriser les arrêts de conteneurs.

## 3. Tests automatisés avec pytest

### 3.1 Lancer les tests

Depuis la racine du dépôt :

```bash
python -m pip install -r test/requirements.txt
python -m pytest -q test/
```

Pour plus de détails :

```bash
python -m pytest -vv test/
```

Pour un seul fichier :

```bash
python -m pytest -vv test/test_leader_unit.py
```

Le test Redis Sentinel arrête temporairement le primaire. Il est opt-in et doit être lancé dans un environnement de test :

```powershell
$env:RUN_REDIS_FAILOVER_TEST = "1"
python -m pytest -vv test/test_redis_failover.py
```

Il restaure le nom du concert utilisé pour prouver le hit cache et redémarre l'ancien primaire à la fin du test.

### 3.2 Fichiers de test

| Fichier | Comportements couverts |
|---|---|
| `test/test_leader_unit.py` | Acquisition du verrou Redis, refus si un autre dispatcher est leader, perte du verrou et passage en passif. |
| `test/test_jobs_unit.py` | Soumission et consultation de jobs, erreurs de job, état passif du dispatcher et service gRPC. |
| `test/test_tcp_unit.py` | Validation des messages TCP/JSON, ping, pull et signalement de fin de job. |
| `test/test_tcp_e2e.py` | Échange sur une socket TCP locale et refus d'un pull par un dispatcher passif. Le cluster Docker complet n'est pas démarré. |
| `test/test_sentinel_client.py` | Création du client Redis à partir de plusieurs adresses Sentinel et rejet des adresses mal formées. |
| `test/test_redis_failover.py` | Test Docker Compose opt-in : après promotion Sentinel, l'API relit un concert depuis le cache répliqué et le dispatcher accepte toujours des jobs. |
| `test/test_database_retry.py` | Réessais des lectures et de l'acquisition de connexion côté API, absence de rejeu automatique d'une écriture, reprise du client worker. |
| `test/test_recovery.py` | Recherche des commandes payées sans PDF, traitement par lots, réaction à l'indisponibilité du dispatcher. |
| `test/test_storage.py` | Initialisation du client S3, création du bucket, dépôt d'un PDF et gestion de certaines erreurs S3. |
| `test/test_order_ticket.py` | Accès au PDF et consultation du statut de génération d'un billet. |
| `test/test_auth.py` | Inscription, connexion, JWT, autorisations et routes protégées. |
| `test/test_cache.py` | Configuration Sentinel, sérialisation JSON, expiration, invalidation, repli PostgreSQL et lecture cache des événements et billets. |
| `test/test_job_lifecycle.py` | Reprise du job d'un worker mort, 3 tentatives, échec définitif, heartbeat, fin rejouable, purge Redis. |
| `test/test_order_flow.py` | Calcul du total, stock insuffisant, billets non en vente, paiement, visibilité des brouillons. |
| `test/test_stock_concurrency.py` | Opt-in PostgreSQL : 20 achats simultanés pour 5 places, sans survente, puis libération du stock des commandes impayées. |
| `test/test_ticket_code.py` | Signature des QR codes, refus des codes falsifiés. |
| `test/test_pdf_generator.py` | Récapitulatif, une page par billet même avec des noms très longs, caractères français. |
| `test/test_metrics_exporter.py` | Calcul et exposition de la métrique de file d'attente. |
| `test/test_HA.py` | Scénarios de bascule Docker Compose (voir section 4), exécutés uniquement avec `--execute`. |

La plupart de ces tests utilisent des mocks ou des fakes pour simuler Redis, la base de données ou les services externes. Le fichier `test/conftest.py` génère les stubs gRPC à partir de `dispatcher/proto/dispatcher.proto` dans un répertoire temporaire.

## 4. Tests de haute disponibilité Docker Compose

### 4.1 Exécution

Depuis la racine du dépôt :

```bash
python test/test_HA.py --execute
```

Pour ignorer un scénario :

```bash
python test/test_HA.py --execute --skip rustfs
```

Valeurs possibles pour `--skip` : `redis`, `postgres`, `dispatcher`, `rustfs`, `api`, `worker`, `nlb`, `nlb-pair`.

Le script lance `docker compose up -d`, exécute les scénarios non ignorés, puis tente de redémarrer les services arrêtés et les deux dispatchers.

Le script n'est pas exécuté par la commande `pytest` standard, car il définit `__test__ = False`.

### 4.2 Scénarios du script

#### Scénario 1 : Redis Sentinel

1. Attendre un maître Redis et au moins deux réplicas vus par Sentinel.
2. Arrêter le conteneur du maître actuel.
3. Attendre qu'un autre maître soit annoncé.
4. Soumettre un job via gRPC.
5. Redémarrer l'ancien maître et attendre le retour de deux réplicas.

Ce scénario vérifie la détection de la bascule et la soumission d'un job après celle-ci.

#### Scénario 2 : PostgreSQL Patroni

1. Identifier le primaire et le réplica.
2. Arrêter le primaire.
3. Attendre que le réplica soit reconnu comme primaire.
4. Vérifier qu'une écriture et une lecture passent par le routeur depuis l'API et le worker.
5. Redémarrer l'ancien primaire et attendre son retour en réplica.

Les sondes créent une table `ha_failover_probe` si nécessaire, insèrent une ligne temporaire et la relisent.

#### Scénario 3 : Dispatcher actif/passif

1. Identifier le dispatcher actif par un ping TCP.
2. Arrêter ce dispatcher avec `SIGKILL`.
3. Attendre que l'autre dispatcher réponde comme actif.
4. Soumettre un job, puis une seconde soumission pour la même commande.
5. Vérifier que les deux soumissions renvoient le même identifiant de job et que le statut reste consultable.

#### Scénario 4 : RustFS

1. Arrêter `rustfs-node4`.
2. Envoyer un objet de test au stockage S3.
3. Relire l'objet et vérifier qu'il est identique.
4. Supprimer l'objet de test.
5. Redémarrer le nœud.

#### Scénario 5 : perte d'une API

1. Tuer un des deux conteneurs `api`.
2. Envoyer 20 requêtes à travers `api-nlb` : toutes doivent répondre 200.
3. Redémarrer le conteneur.

#### Scénario 6 : mort d'un worker

1. Arrêter les workers et soumettre un job.
2. Un faux worker prend le job puis ne donne plus signe de vie.
3. Redémarrer les workers et vérifier que l'un d'eux reprend le job (tentative 2) après 30 secondes sans heartbeat.

La commande est fictive : le scénario vérifie la reprise du job, pas la production du PDF.

#### Scénario 7 : redémarrage du NLB dispatcher

1. Arrêter `dispatcher-a` et attendre que `dispatcher-b` soit actif.
2. Redémarrer `nlb-dispatcher`.
3. Vérifier qu'un job peut être soumis.

#### Scénario 8 : perte d'un NLB de chaque type

1. Tuer un exemplaire de `frontend-nlb`, `api-nlb` et `nlb-dispatcher`.
2. Envoyer 20 requêtes par le port public et soumettre un job.
   Une requête perdue au plus est tolérée au moment de la panne ; les dix dernières doivent toutes réussir.
3. Redémarrer les exemplaires tués, puis recommencer avec les trois autres.

### 4.3 Rapport

Le script affiche `PASS` ou `FAIL` pour chaque scénario, puis un résumé avec le nombre de scénarios réussis, échoués et le total.

## 5. Scénarios non couverts par `test/test_HA.py`

- perte d'une instance frontend ;
- perte d'un membre etcd ;
- panne de `public-entry`, de `postgres-router` ou du proxy `rustfs` ;
- partition réseau entre plusieurs machines ;
- panne complète de l'hôte Docker ;
- perte ou corruption d'un volume ;
- restauration depuis une sauvegarde ;
- perte de plusieurs nœuds RustFS ;
- perte de la majorité des membres etcd ou des Sentinels.

## 6. Interprétation

- Un test unitaire réussi valide le cas qu'il couvre, souvent dans un environnement simulé.
- Un test TCP local valide l'échange couvert, pas le déploiement multi-conteneurs.
- Un scénario `PASS` de `test/test_HA.py` valide le parcours décrit par le script dans l'environnement où il a été lancé.
- Un healthcheck vert ne suffit pas à démontrer le bon fonctionnement de l'application : une opération fonctionnelle (lecture, écriture, soumission de job) est vérifiée dans les scénarios.

## 7. Comptes rendus

### 7.1 Tests pytest

| Champ | Valeur |
|---|---|
| Commande | `python -m pytest -q test/` |
| Résultat (tests réussis, échoués, ignorés) | 108, 0, 3 (les 3 tests d'intégration ont réussi, lancés séparément, avant l'ajout du QR code) |

Pour exécuter aussi les 3 tests d'intégration, démarrer le projet puis définir ces variables dans PowerShell avant de lancer `pytest` (le test Redis arrête temporairement le primaire) :

```powershell
$env:RUN_REDIS_FAILOVER_TEST = "1"

$env:RUN_POSTGRES_INTEGRATION = "1"
$env:PGPASSWORD = "valeur de POSTGRES_PASSWORD dans .env"

$env:RUN_RUSTFS_INTEGRATION = "1"
$env:RUSTFS_ENDPOINT = "http://127.0.0.1:9000"
$env:RUSTFS_ACCESS_KEY = "valeur de RUSTFS_ACCESS_KEY dans .env"
$env:RUSTFS_SECRET_KEY = "valeur de RUSTFS_SECRET_KEY dans .env"
```

### 7.2 Tests de haute disponibilité

Exécution antérieure à la nouvelle mise en page des PDF et au QR code, qui ne modifient que le worker.

| Scénario | Résultat |
|---|---|
| Redis Sentinel | PASS |
| PostgreSQL Patroni | PASS |
| Dispatcher actif/passif | PASS |
| RustFS | PASS |
| Perte d'une API | PASS |
| Mort d'un worker | PASS |
| Redémarrage du NLB dispatcher | PASS |
| Perte d'un NLB de chaque type | PASS (39 requêtes sur 40 servies) |
| Durée totale | Environ 6 minutes |

Informations complémentaires à consigner pour chaque exécution :

- date et heure ;
- branche et commit ;
- version de Docker et de Docker Compose ;
- commande exécutée, avec les éventuelles options `--skip` ;
- rapport complet affiché par le script ;
- services qui n'ont pas redémarré.

## 8. Limites

Les résultats valent pour le code, la configuration et l'environnement utilisés lors de l'exécution. Une modification du code ou de l'infrastructure demande de relancer les tests.

La haute disponibilité des conteneurs sur un seul hôte ne protège pas contre la panne de cet hôte.