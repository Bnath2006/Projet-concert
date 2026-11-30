# Redondance de l'infrastructure

## 1. Objet et vocabulaire

La redondance consiste à dupliquer une ressource — instance applicative, nœud de données, service de coordination ou stockage — afin qu'une autre puisse prendre le relais ou continuer à servir les requêtes.

Elle contribue à la haute disponibilité, mais ne la garantit pas à elle seule. Pour qu'une ressource redondante soit utile, il faut également un mécanisme de détection, une décision de bascule, un point d'accès qui dirige les clients vers la ressource survivante et un contrôle de cohérence des données.

Ce document décrit les duplications présentes dans le dépôt et leurs limites. Il ne suppose pas que les conteneurs soient placés sur des hôtes physiques séparés.

## 2. Inventaire de la redondance

| Couche | Nombre configuré | Type de redondance | Mécanisme de continuité |
|---|---:|---|---|
| Frontend | 2 | Réplicas sans état serveur partagé | `frontend-nlb` distribue les requêtes |
| API | 2 | Réplicas applicatifs | `api-nlb` distribue les requêtes |
| Dispatcher | 2 | Actif/passif | Verrou Redis avec TTL et Nginx `stream` |
| Workers | 3 | Réplicas de consommateurs | Plusieurs consommateurs du même groupe Redis Streams |
| PostgreSQL | 2 | Primaire/réplica | Réplication WAL, Patroni, promotion et routeur |
| etcd | 3 | Cluster de consensus | Quorum de 2 membres sur 3 |
| Redis | 1 primaire + 2 réplicas | Réplication primaire/réplicas | Redis Sentinel, quorum de 2 sur 3 |
| Redis Sentinel | 3 | Processus de surveillance | Détection et orchestration d'une promotion Redis |
| RustFS | 4 | Nœuds de stockage configurés en ensemble d'erasure coding | Proxy Nginx et configuration RustFS distribuée |
| Monitoring | 1 ensemble | Pas de redondance déclarée | Prometheus, Grafana et cAdvisor uniques |

Les nombres ci-dessus proviennent de la définition Compose. Ils représentent des instances de conteneurs, pas des machines physiques indépendantes.

## 3. Redondance des composants applicatifs

### 3.1 Frontend

Deux conteneurs Nginx servent les mêmes ressources statiques (`index.html`, `styles.css`, `app.js`). Comme le frontend ne contient pas de session serveur, plusieurs instances peuvent répondre aux requêtes sans synchronisation de session entre elles.

`frontend-nlb` maintient un upstream vers le service Compose `frontend`. Les adresses sont résolues par le DNS Docker avec un cache court. Une instance peut ainsi être remplacée sans devoir modifier manuellement l'adresse cible dans la configuration.

### 3.2 API

Deux instances FastAPI reçoivent les requêtes derrière `api-nlb`. L'état métier principal — utilisateurs, événements, tickets, commandes et chemin des PDF — est stocké dans PostgreSQL. Le jeton JWT est porté par le client et chaque API vérifie son contenu ainsi que le rôle en base ; la session n'est donc pas liée à une mémoire locale d'une instance.

Les deux instances peuvent démarrer la tâche de reprise des commandes payées sans PDF. La déduplication atomique du dispatcher par identifiant de commande évite de produire plusieurs jobs pour une même commande dans le cas normal.

### 3.3 Répartiteurs : trafic versus traitement

Les répartiteurs Nginx applicatifs distribuent les connexions vers plusieurs instances. Le dispatcher, lui, n'est pas actif/actif : deux processus concourent pour un verrou Redis, mais un seul doit exposer les serveurs gRPC et TCP à un instant donné.

Cette distinction évite de confondre la duplication des processus et la duplication de l'autorité sur une file de tâches.

## 4. Redondance de PostgreSQL et d'etcd

### 4.1 PostgreSQL

Deux répertoires de données indépendants sont montés dans deux volumes Docker : `postgres_data` et `postgres_replica_data`. Patroni coordonne les rôles primaire et réplica. Le réplica reçoit les WAL du primaire et peut être promu selon l'état du cluster et du DCS.

Le routeur `postgres-router` surveille le endpoint Patroni `/primary` des deux nœuds et route automatiquement le trafic vers le nouveau primaire (HAProxy) lorsque celui-ci change. Les applications conservent une adresse de connexion stable.

La réplication est configurée en mode WAL (`wal_level: replica`, `hot_standby: on`). Aucun mode synchrone Patroni n'est activé explicitement dans le fichier de configuration consulté. Par conséquent :

- une copie du jeu de données existe sur le réplica ;
- les données en cours de réplication peuvent être en retard ;
- le retard maximal configuré pour l'éligibilité à la promotion est de 1 Mio ;
- il n'est pas correct de garantir une absence totale de perte lors d'une panne brutale du primaire.

### 4.2 etcd

Les trois membres etcd disposent de volumes séparés. Un quorum de deux membres permet de continuer à prendre des décisions. La perte d'un seul membre est tolérée du point de vue du quorum ; la perte de deux membres suspend la majorité et bloque les décisions de coordination qui nécessitent le DCS.

La séparation des volumes ne protège pas contre la perte du disque physique si tous les volumes sont hébergés sur la même machine.

## 5. Redondance de Redis et de la file de tâches

Redis comporte un primaire et deux réplicas. Chaque instance de données possède son propre volume. Trois Sentinels surveillent le nom de maître `concert-master` avec un quorum de deux.

Le dispatcher et l'exporter de métriques découvrent le primaire auprès des Sentinels ; ils ne supposent pas que `redis-primary` restera maître toute la durée de vie du cluster.

Les tâches sont conservées dans le Redis Stream `ticket_jobs`. Le groupe `workers` permet à plusieurs workers de consommer la file. Le suivi des messages non acquittés et `XAUTOCLAIM` permettent à un consommateur de reprendre un message dont le worker précédent ne donne plus de heartbeat.

La protection reste soumise à la réplication et à la persistance Redis. AOF est activé, mais la réplication entre primaire et réplicas est asynchrone. La file doit donc être testée après une promotion Sentinel, et sauvegardée ou reconstruite selon la politique de reprise retenue.

## 6. Redondance du stockage des billets

RustFS est configuré sur quatre services (`rustfs-node1` à `rustfs-node4`), chacun avec un volume indépendant. Le paramètre `RUSTFS_ERASURE_SET_DRIVE_COUNT` est positionné à `4` et la configuration de volumes référence les quatre nœuds.

Le proxy `rustfs` distribue les requêtes avec `least_conn`. Il dispose de délais de connexion et de transfert, ainsi que d'une politique de réessai vers les upstreams sur plusieurs catégories d'erreurs HTTP et réseau.

Le code applicatif s'adresse au point d'accès unique `http://rustfs:9000`. Les workers créent le bucket `tickets` s'il n'existe pas et y écrivent des objets `tickets/order_<id>.pdf`.

Le mode erasure coding n'est pas une sauvegarde. Avant d'annoncer un niveau précis de tolérance, il faut vérifier le nombre de disques/nœuds qui peuvent être indisponibles pour les lectures et les écritures avec la version effectivement déployée. Le comportement pendant une reconstruction et la durée de dégradation doivent également être testés.

## 7. Cohérence, identifiants et reprise

Plusieurs éléments limitent les doublons lors des reprises :

- La création des utilisateurs, événements et commandes possède des clés de requête (`api_request_id`) utilisées pour retrouver une opération déjà réalisée après une interruption.
- La création de commande verrouille les billets concernés et met à jour le stock et les lignes dans une seule transaction PostgreSQL.
- Le script Lua de soumission Redis associe atomiquement une commande à son job (`order_job:<id>`).
- Le worker réutilise une clé objet déterministe pour chaque commande.
- L'écriture du chemin PDF en base peut être rejouée avec la même valeur.

Ces mécanismes favorisent l'idempotence, mais ne remplacent pas la vérification des états après une panne survenue entre deux systèmes différents (par exemple, après le dépôt S3 mais avant l'acquittement Redis).

## 8. Limites et domaines de panne communs

### 8.1 Déploiement sur un seul hôte

Le `docker-compose.yaml` décrit un ensemble de conteneurs sur un moteur Docker. Si tous les conteneurs tournent sur un même serveur, ils partagent notamment :

- le même système d'exploitation et le même noyau ;
- la même alimentation et la même carte mère ;
- le même moteur Docker ;
- souvent le même stockage physique et la même interface réseau.

Une panne de l'hôte peut donc interrompre toutes les copies en même temps. Pour obtenir une redondance d'infrastructure, il faut planifier plusieurs hôtes, distribuer les instances et les volumes, fournir un réseau adapté et définir la réplication ou la sauvegarde inter-site.

### 8.2 Points uniques dans le Compose

Les services `frontend-nlb`, `api-nlb`, `nlb-dispatcher`, `postgres-router` et `rustfs` sont des points d'entrée uniques. Les services Prometheus, Grafana et cAdvisor ne sont pas répliqués. Ces composants constituent des points à traiter avant de revendiquer une haute disponibilité de bout en bout.

### 8.3 Sauvegarde distincte

Les volumes nommés préservent les données après un simple `docker compose down`, mais peuvent être supprimés avec `docker compose down -v`, ou être perdus avec le disque hôte. Une sauvegarde doit être indépendante des volumes actifs, chiffrée, conservée sur un autre support et régulièrement restaurée en test.

## 9. Recommandations d'évolution

1. Répartir les rôles de données et les réplicas applicatifs sur plusieurs hôtes ou zones de panne.
2. Redonder les points d'entrée Nginx et fournir une adresse virtuelle ou un répartiteur externe.
3. Définir un RPO PostgreSQL explicite et décider si la réplication synchrone est nécessaire.
4. Documenter la politique de persistance Redis, la rétention des Streams et la restauration de la file.
5. Tester le niveau de tolérance RustFS avec des pannes de nœuds et des écritures/lectures contrôlées.
6. Mettre en place des sauvegardes cohérentes PostgreSQL et RustFS et vérifier leur restauration.
7. Ajouter des alertes, des journaux centralisés et des tests de charge avant d'augmenter le nombre de réplicas.

## 10. Validation

Pour vérifier que la redondance fonctionne réellement, il faut provoquer la perte d'une instance à la fois, constater la continuité fonctionnelle et mesurer le temps de reprise. La matrice de scénarios est détaillée dans [Tests de haute disponibilité](tests-haute-dispo.md).
