# Tests de haute disponibilité

## 1. Objectif

Ce document décrit comment vérifier le comportement du projet lorsqu'un service ou un nœud de données devient indisponible. Il complète les tests automatisés du dossier `test/` par des scénarios de panne exécutés sur l'environnement Docker Compose.

Les tests de bascule interrompent volontairement des services. Ils doivent être réalisés sur une plateforme de test, avec des données synthétiques et une sauvegarde vérifiée. Ne pas les exécuter sur un environnement de production ou sur une machine partagée sans autorisation et fenêtre de maintenance.

## 2. Ce que couvrent déjà les tests automatisés

Les tests présents dans le dépôt couvrent plusieurs comportements ciblés :

| Fichier | Couverture observée |
|---|---|
| `test/test_leader_unit.py` | Acquisition du verrou Redis, refus d'acquisition si un autre leader le possède, perte du verrou et rétrogradation en passif |
| `test/test_jobs_unit.py` | Soumission et consultation de jobs, erreurs de job, état passif du dispatcher et service gRPC |
| `test/test_tcp_unit.py` | Validation des messages TCP/JSON, ping, pull et signalement de fin de job |
| `test/test_tcp_e2e.py` | Échange réel sur une socket TCP locale et refus d'un pull par un dispatcher passif |
| `test/test_sentinel_client.py` | Construction du client Redis à partir de plusieurs Sentinels et rejet d'adresses mal formées |
| `test/test_database_retry.py` | Réessai des lectures et de l'acquisition de connexion API, absence de rejeu automatique d'une écriture, reprise du client worker |
| `test/test_recovery.py` | Recherche des commandes payées sans PDF, traitement par lots et réaction à une indisponibilité du dispatcher |
| `test/test_storage.py` | Initialisation du client S3, création du bucket, dépôt d'un PDF et gestion de certaines erreurs S3 |
| `test/test_order_ticket.py` | Accès au PDF et consultation du statut de génération d'un billet |
| `test/test_auth.py` | Inscription, connexion, JWT, autorisations et scénarios liés aux routes protégées |
| `test/test_metrics_exporter.py` | Calcul et exposition de la métrique de file d'attente |

La majorité de ces tests utilise des doubles (mocks, fakes) pour simuler Redis, la base ou les services externes. Le test TCP de bout en bout ouvre une socket locale, mais ne déploie pas le cluster multi-conteneurs complet.

**Important :** la présence d'un test unitaire de verrou ou de client Sentinel ne prouve pas qu'une bascule complète de Redis, PostgreSQL, etcd ou RustFS a été réussie dans Docker. Les scénarios ci-dessous sont des procédures de validation à exécuter et à consigner séparément.

## 3. Préparation de la campagne

### 3.1 Démarrer l'environnement

Configurer `.env`, puis lancer :

```bash
docker compose config -q
docker compose up -d --build
docker compose ps
```

Attendre que les services critiques soient opérationnels. Contrôler les journaux avant de provoquer une panne :

```bash
docker compose logs --tail=100 postgres postgres-replica postgres-router
docker compose logs --tail=100 redis-primary redis-replica-1 redis-replica-2 redis-sentinel-1 redis-sentinel-2 redis-sentinel-3
docker compose logs --tail=100 dispatcher-a dispatcher-b worker
```

### 3.2 Vérifier les rôles initiaux

Lister les rôles Patroni :

```bash
docker compose exec postgres patronictl -c /run/patroni.yml list
```

Identifier le dispatcher actif dans ses logs :

```bash
docker compose logs dispatcher-a dispatcher-b
```

Le nœud actif journalise qu'il devient `ACTIF`. L'autre doit rester passif.

Interroger Sentinel :

```bash
docker compose exec redis-sentinel-1 redis-cli -p 26379 SENTINEL get-master-addr-by-name concert-master
```

### 3.3 Établir un scénario nominal

1. Ouvrir l'application sur `http://localhost:8080`.
2. Créer un compte de test ou utiliser un compte de test existant.
3. Vérifier qu'une liste d'événements et de billets est accessible.
4. Créer une commande à partir d'un billet de test.
5. Déclencher l'étape de paiement simulée.
6. Vérifier que le job est traité et que le PDF devient téléchargeable.
7. Noter l'identifiant de commande et vérifier que la commande possède un `pdf_path`.

Le paiement n'est pas une transaction bancaire : ce parcours ne doit utiliser aucune donnée de carte bancaire réelle.

## 4. Scénarios de bascule

Pour chaque scénario, relever l'heure de début, l'heure de retour au service, le résultat fonctionnel, les erreurs visibles et les journaux associés. Ne pas supposer un temps de reprise garanti avant de l'avoir mesuré.

### Test 1 — Perte d'une instance API

**But :** vérifier qu'une instance FastAPI restante continue à répondre derrière `api-nlb`.

1. Lister les conteneurs API :
   ```bash
   docker compose ps -q api
   ```
2. Choisir un identifiant de conteneur et l'arrêter pour le test :
   ```bash
   docker stop <id_conteneur_api>
   ```
3. Répéter des requêtes de consultation des événements et billets et vérifier leur réponse.
4. Observer les logs de `api-nlb` et l'état des conteneurs.
5. Redémarrer le service arrêté :
   ```bash
   docker compose up -d api
   ```

**Résultat attendu :** les requêtes peuvent être servies par l'instance encore disponible. Une erreur transitoire au moment de la coupure ou de la mise à jour DNS reste possible et doit être consignée.

### Test 2 — Perte d'une instance frontend

**But :** vérifier la poursuite du service statique par l'autre réplica.

1. Exécuter `docker compose ps -q frontend`.
2. Arrêter un seul conteneur frontend avec `docker stop <id_conteneur_frontend>`.
3. Recharger la page d'accueil et naviguer vers quelques pages.
4. Vérifier les logs de `frontend-nlb`.
5. Restaurer l'instance avec `docker compose up -d frontend`.

**Résultat attendu :** le site reste accessible par l'instance restante, sous réserve d'une courte interruption de connexion.

### Test 3 — Perte du primaire PostgreSQL

**But :** vérifier la promotion du réplica et le changement de cible du routeur.

1. Exécuter `patronictl list` pour identifier le service qui héberge le primaire actuel (`postgres` ou `postgres-replica`).
2. Dans un environnement de test uniquement, arrêter le conteneur primaire identifié. Par exemple, si le primaire est `postgres` :
   ```bash
   docker compose stop postgres
   ```
3. Observer les logs Patroni et `postgres-router`.
4. Attendre que le réplica soit promu et que le routeur détecte la nouvelle cible.
5. Vérifier de nouveau `patronictl list` depuis le membre restant.
6. Exécuter une lecture via l'API, puis une écriture de test contrôlée.
7. Redémarrer le service arrêté :
   ```bash
   docker compose up -d postgres
   ```
8. Vérifier son réintégration au cluster et son rôle final.

**Résultat attendu :** Patroni promeut un membre éligible, `postgres-router` bascule vers le nouveau leader et les nouvelles connexions applicatives atteignent le primaire. Les connexions déjà ouvertes peuvent échouer au moment de la bascule. En raison de la réplication asynchrone, vérifier les dernières écritures et ne pas supposer un RPO nul.

### Test 4 — Perte d'un membre etcd

**But :** confirmer que le quorum reste disponible avec deux membres sur trois.

1. Choisir un membre etcd et l'arrêter :
   ```bash
   docker compose stop etcd-1
   ```
2. Observer la santé des deux autres membres et le fonctionnement Patroni.
3. Vérifier que le rôle PostgreSQL reste identifiable et que les requêtes de lecture fonctionnent.
4. Redémarrer le membre :
   ```bash
   docker compose up -d etcd-1
   ```
5. Vérifier son retour dans le cluster.

**Résultat attendu :** le quorum de deux membres reste disponible. Ne pas arrêter deux membres simultanément dans le cadre de ce test de tolérance simple : la majorité serait perdue et le DCS ne pourrait plus assurer normalement les décisions de coordination.

### Test 5 — Perte du primaire Redis

**But :** contrôler la détection Sentinel, la promotion d'un réplica et la reconnexion des clients.

1. Confirmer l'adresse du maître avec `SENTINEL get-master-addr-by-name`.
2. Arrêter le conteneur primaire Redis identifié. Dans le déploiement initial, le service peut être `redis-primary` :
   ```bash
   docker compose stop redis-primary
   ```
3. Observer les logs des trois Sentinels et vérifier qu'un nouveau maître est annoncé.
4. Contrôler la reconnexion des dispatchers, de l'exporter et des workers.
5. Soumettre ou traiter une commande de test et vérifier l'état de la file.
6. Restaurer le service arrêté et contrôler son rôle dans le cluster.

**Résultat attendu :** une majorité de Sentinels détecte l'indisponibilité et promeut un réplica. Les clients qui utilisent la découverte Sentinel retrouvent le maître. Mesurer le temps d'interruption et vérifier les jobs présents avant et après la bascule : la réplication Redis est asynchrone.

### Test 6 — Perte du dispatcher actif

**But :** vérifier l'élection du passif et le maintien de la soumission/consommation des jobs.

1. Identifier le dispatcher qui journalise le passage `ACTIF`.
2. Arrêter ce service, par exemple :
   ```bash
   docker compose stop dispatcher-a
   ```
3. Observer le second dispatcher : il doit acquérir le verrou après expiration ou libération du verrou précédent et démarrer gRPC/TCP.
4. Vérifier que `nlb-dispatcher` transmet à nouveau les appels.
5. Créer une commande de test et suivre la génération du PDF.
6. Redémarrer le dispatcher arrêté et vérifier qu'il reste passif tant que l'autre conserve le verrou.

**Résultat attendu :** un seul dispatcher devient actif. Le verrou a un TTL de 10 secondes et est renouvelé toutes les 3 secondes ; le temps réellement mesuré dépend aussi des délais Nginx et de la reconnexion des clients.

### Test 7 — Arrêt d'un worker pendant un job

**But :** vérifier la reprise d'un message dont le consommateur ne donne plus de heartbeat.

1. Arrêter les workers avant de soumettre une commande de test, ou identifier le worker qui traite un job dans ses logs.
2. Arrêter un seul worker pendant le traitement.
3. Observer le job dans la file et laisser dépasser le délai d'inactivité de 30 secondes sans heartbeat.
4. Redémarrer ou laisser disponibles les autres workers.
5. Vérifier que le job est repris, que le PDF est disponible et que l'état final est cohérent.

**Résultat attendu :** un autre consommateur peut réclamer le message inactif avec `XAUTOCLAIM`. Le nombre de tentatives est limité à 3. Un job qui dépasse cette limite peut finir à l'état `failed`.

### Test 8 — Perte d'un nœud RustFS

**But :** vérifier le comportement du proxy S3 et du cluster pendant une perte de nœud.

1. Vérifier qu'un PDF de test existe et peut être téléchargé.
2. Arrêter un seul service RustFS, par exemple `rustfs-node1` :
   ```bash
   docker compose stop rustfs-node1
   ```
3. Tester une lecture d'objet existant et, si le cluster l'autorise, une écriture d'un nouvel objet non critique.
4. Observer les logs du proxy `rustfs` et l'état des nœuds restants.
5. Redémarrer le nœud et vérifier sa réintégration ainsi que l'intégrité de l'objet.

**Résultat attendu :** le proxy tente les upstreams disponibles. La capacité effective de lecture et d'écriture dépend des règles de quorum et d'erasure coding de la version RustFS ; elle doit être mesurée. Ne pas déclarer une tolérance à trois pannes sur la seule base de quatre conteneurs.

### Test 9 — Contrôle de la supervision pendant les pannes

**But :** vérifier que les défaillances sont visibles dans Prometheus et Grafana.

1. Accéder à Grafana et ouvrir `Concert - Vue d'ensemble`.
2. Observer les métriques CPU/mémoire, le nombre de conteneurs, le lag de jobs et les rôles Patroni/etcd.
3. Pendant les scénarios précédents, consulter les cibles Prometheus :
   ```bash
   docker compose exec prometheus wget -qO- 'http://127.0.0.1:9090/api/v1/targets'
   ```
4. Vérifier que la cible indisponible est marquée `DOWN`, ou que le changement de rôle apparaît dans les séries temporelles.

**Résultat attendu :** les pannes des cibles scrappées sont visibles. La collecte est périodique (15 secondes) : un délai est donc normal. L'historique ne couvre que la période pendant laquelle Prometheus collecte effectivement ces métriques.

## 5. Résultats à consigner

Pour chaque scénario, remplir une fiche de résultat. Les temps ne doivent pas être inventés ni copiés d'une valeur théorique : ils doivent venir de la mesure de l'essai.

| Champ | Valeur à renseigner |
|---|---|
| Scénario | Composant et panne provoquée |
| Date et environnement | Date, branche/commit, machine de test |
| État initial | Rôles, nombre de réplicas, état des healthchecks |
| Heure de début | Horodatage de l'arrêt ou de la coupure |
| Heure de reprise | Horodatage de la première opération fonctionnelle |
| Durée constatée | Différence entre les deux horodatages |
| Fonction testée | Lecture, écriture, commande, PDF, etc. |
| Données vérifiées | Identifiants de commande, job, PDF ou enregistrements |
| Pertes/écarts | Écritures manquantes, jobs perdus, erreurs ou doublons |
| Conclusion | Réussi, partiellement réussi, échoué |
| Preuves | Extraits de logs, captures, requêtes ou résultats de test |

## 6. Critères d'acceptation généraux

Un scénario est considéré comme réussi seulement si les points applicables sont vérifiés :

- le service survivant est identifié et reprend bien le rôle prévu ;
- le chemin applicatif est de nouveau opérationnel ;
- les données nécessaires restent accessibles ;
- aucune commande ni aucun billet n'est créé en double ;
- les jobs terminés sont acquittés et les jobs abandonnés sont repris ou signalés en échec ;
- les erreurs et la durée de reprise sont consignées ;
- le composant arrêté peut être redémarré et réintégré sans dégrader le cluster.

Une simple absence de conteneur arrêté ou un healthcheck vert ne suffit pas : il faut effectuer une opération fonctionnelle de lecture ou d'écriture après la bascule.

## 7. Exécuter les tests automatisés

Avec Python et les dépendances indiquées dans le dépôt :

```bash
python -m pip install -r test/requirements.txt -r worker/requirements.txt
python -m pytest -q test/
```

Pour diagnostiquer un test précis :

```bash
python -m pytest -vv test/test_leader_unit.py
python -m pytest -vv test/test_jobs_unit.py
python -m pytest -vv test/test_database_retry.py
python -m pytest -vv test/test_recovery.py
python -m pytest -vv test/test_storage.py
```

Les tests utilisent `test/conftest.py` pour générer les stubs gRPC à partir de `dispatcher/proto/dispatcher.proto` dans un répertoire temporaire.

## 8. Limites de la campagne

Les procédures ci-dessus définissent les vérifications à réaliser ; elles ne constituent pas un procès-verbal de tests déjà exécutés. Aucun résultat de bascule, RTO, RPO ou test de restauration n'est affirmé dans cette documentation.

Les scénarios proposés ne couvrent pas encore de manière automatisée :

- la partition réseau entre plusieurs hôtes ;
- la panne complète du serveur Docker ;
- la corruption ou la perte du disque qui porte les volumes ;
- la restauration depuis une sauvegarde externe ;
- la surcharge simultanée de tous les services ;
- la perte de plusieurs nœuds RustFS ou la reconstruction complète de l'ensemble ;
- la perte de la majorité etcd ou Sentinel.

Ces cas doivent être traités dans un plan de test complémentaire avant d'utiliser la plateforme pour des commandes réelles.
