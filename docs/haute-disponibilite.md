# Haute disponibilité

## 1. Objectif

La haute disponibilité vise à maintenir les principales fonctions de la billetterie lorsqu'un composant applicatif ou une instance de données tombe en panne. Le projet utilise plusieurs réplicas, des mécanismes d'élection, des contrôles de santé, des réplicas de données et des files persistantes pour limiter l'interruption de service.

La haute disponibilité décrite ici concerne les mécanismes présents dans `docker-compose.yaml` et les sources associées. Elle ne constitue pas un engagement de SLA : les temps de reprise dépendent de la charge, de l'hôte, du réseau et de l'état des données. Ils doivent être mesurés avec les scénarios de `tests-haute-dispo.md`.

## 2. Vue des mécanismes

| Domaine | Dispositif | Comportement attendu en cas de panne |
|---|---|---|
| Frontend | 2 instances derrière `frontend-nlb` | Les requêtes peuvent être envoyées vers l'instance encore disponible |
| API | 2 instances derrière `api-nlb` | Les requêtes peuvent continuer sur l'instance restante |
| PostgreSQL | 2 nœuds Patroni, 3 nœuds etcd, routeur dédié | Le réplica peut être promu et le routeur peut changer de cible |
| Redis | 1 primaire, 2 réplicas, 3 Sentinels | Sentinel peut élire un réplica comme nouveau primaire |
| Dispatcher | 2 nœuds avec verrou Redis actif/passif | Le nœud passif prend le rôle actif après expiration du verrou |
| Workers | 3 instances | Un job abandonné peut être repris après expiration du délai de heartbeat |
| Stockage objet | 4 processus RustFS et proxy Nginx | Le proxy essaie les autres nœuds ; la disponibilité réelle dépend du quorum et du comportement du cluster RustFS |
| Supervision | Prometheus, Grafana et cAdvisor | Permet de diagnostiquer les défaillances, mais n'est pas lui-même redondé |

## 3. Disponibilité de l'application web

Le service `frontend` est configuré avec deux réplicas. `frontend-nlb` distribue les requêtes vers les conteneurs frontend. Les requêtes `/api/` émises par le frontend passent ensuite par `api-nlb`, qui distribue les appels vers les instances FastAPI.

`frontend-nlb` et `api-nlb` travaillent en TCP (couche 4) : si une instance refuse la connexion, ils essaient la suivante. Les deux configurations Nginx utilisent le résolveur DNS intégré à Docker (`127.0.0.11`) et la résolution dynamique des upstreams. Cela permet de suivre le remplacement d'une adresse IP de conteneur après une recréation ou une mise à l'échelle, sans conserver indéfiniment une ancienne adresse.

Les services API et frontend déclarent des healthchecks. Une instance qui ne répond plus au contrôle de santé peut être marquée comme non saine par Docker. Il faut toutefois distinguer ce contrôle de santé du mécanisme de réparation : le healthcheck signale un état ; `restart: unless-stopped` et l'orchestrateur assurent le redémarrage du conteneur, tandis que Nginx répartit les connexions vers les upstreams disponibles.

### Redondance des NLB

Chaque NLB existe en deux exemplaires, tous deux actifs.

- **NLB privés (`api-nlb`, `nlb-dispatcher`) :** le DNS de Docker renvoie les adresses des deux exemplaires. Le Nginx du frontend, le client gRPC de l'API et la socket TCP des workers essaient l'autre adresse si la première ne répond pas.
- **NLB public (`frontend-nlb`) :** deux conteneurs ne peuvent pas publier le même port de l'hôte. Le conteneur `public-entry` détient donc l'adresse et le port `8080`, et les deux NLB partagent son réseau (`network_mode: service:public-entry`), comme les conteneurs d'un pod Kubernetes. Ils écoutent ensemble sur le port 80 grâce à `reuseport` : le noyau répartit les nouvelles connexions entre eux. Si l'un s'arrête, l'autre les reçoit toutes.

Les connexions qui traversent un NLB au moment de sa panne sont coupées ; les nouvelles passent par l'autre, après une attente d'environ 1 seconde pour la première. Une requête envoyée à cet instant peut recevoir une erreur, notamment si Nginx met à jour son DNS pendant cette seconde : il suffit de la relancer.

**Limite :** `public-entry` reste unique. Il ne traite aucun trafic, mais son arrêt coupe l'accès public, et les deux `frontend-nlb` doivent alors être recréés avec lui (`docker compose up -d --force-recreate public-entry frontend-nlb`). Sur plusieurs serveurs Linux, une IP virtuelle (keepalived/VRRP) le remplacerait.

## 4. Haute disponibilité de PostgreSQL

### 4.1 Membres et coordination

Deux conteneurs PostgreSQL (`postgres` et `postgres-replica`) exécutent Patroni. Trois membres etcd (`etcd-1`, `etcd-2`, `etcd-3`) forment le Distributed Configuration Store de Patroni.

Un cluster etcd à trois membres nécessite une majorité de deux membres pour conserver son quorum. La perte d'un membre isolé ne doit donc pas empêcher la coordination. La perte de deux membres prive le cluster de majorité : il ne faut pas s'attendre à une nouvelle élection fiable tant que le quorum n'est pas rétabli.

### 4.2 Réplication et promotion

PostgreSQL utilise la réplication en flux WAL (`wal_level: replica`, `hot_standby: on`). Patroni est configuré avec des slots de réplication et `pg_rewind`. Les paramètres de coordination observés dans la configuration sont :

- TTL du leader : 20 secondes ;
- boucle de contrôle : 5 secondes ;
- délai de reprise : 5 secondes ;
- retard maximal pris en compte lors d'une promotion : 1 048 576 octets (1 Mio).

En cas de perte du primaire, Patroni s'appuie sur le DCS etcd et sur l'état du réplica pour choisir une nouvelle instance primaire. Le détail du délai réel dépend de la détection et des conditions de promotion.

La configuration ne déclare pas de `synchronous_mode` Patroni. La réplication doit donc être considérée comme asynchrone dans la documentation d'exploitation : une écriture récemment acquittée par l'ancien primaire peut ne pas avoir encore été reçue par le réplica au moment de la promotion. La haute disponibilité ne doit pas être présentée comme une garantie de RPO nul.

### 4.3 Routage vers le primaire

`postgres-router` (HAProxy, mode TCP) interroge périodiquement les API REST Patroni sur les deux nœuds, en testant le chemin `/primary` (`inter 2s`, `fall 3`, `rise 2`). Seul le nœud qui répond 200 reçoit le trafic ; lorsque le leader change, les sessions vers l'ancien nœud sont coupées (`on-marked-down shutdown-sessions`), sans régénération de configuration ni rechargement. Les applications se connectent toujours au nom `postgres-router`, et non à l'adresse d'un nœud particulier.

### 4.4 Reprise des connexions applicatives

L'API utilise un pool `asyncpg` avec un wrapper de reprise sur certaines erreurs transitoires. Les lectures SQL et l'acquisition d'une connexion sont réessayées. Les écritures SQL ne sont pas automatiquement rejouées par le wrapper générique, afin d'éviter de dupliquer une opération dont le résultat est devenu incertain après la coupure ; les routes concernées les rejouent explicitement, avec une clé `api_request_id`. Les réessais imbriqués ne se multiplient pas et s'arrêtent après 40 secondes, avant le délai de 60 secondes de Nginx.

Le worker réessaie également les erreurs de connexion PostgreSQL transitoires. Une transaction interrompue doit néanmoins être considérée comme échouée ; l'application doit reprendre l'action au niveau métier lorsque son idempotence est établie.

## 5. Haute disponibilité de Redis

Le service Redis comprend un primaire, deux réplicas et trois Sentinels. Les nœuds de données utilisent AOF (`appendonly yes`) et les réplicas sont configurés pour suivre le primaire. Sentinel surveille le groupe `concert-master`.

Les deux instances FastAPI accèdent au même cache via Sentinel et `redis-network`; elles ne conservent pas de cache local. Le client Sentinel redécouvre le primaire lors d'une bascule.

Les listes et détails d'événements expirent après 60 secondes, ceux des billets après 5 secondes. La création ou la modification d'un événement invalide les clés d'événements, et la création ou l'expiration d'une commande invalide les clés de billets. Si Redis ne répond pas, l'API journalise l'erreur et sert la requête depuis PostgreSQL. Une invalidation manquée peut toutefois laisser une ancienne entrée jusqu'à son expiration.

Les paramètres configurés sont notamment :

- quorum Sentinel : 2 ;
- `down-after-milliseconds` : 5 000 ms ;
- `failover-timeout` : 60 000 ms ;
- un réplica synchronisé à la fois (`parallel-syncs: 1`).

Lorsque le primaire est déclaré subjectivement puis objectivement indisponible par une majorité de Sentinels, Sentinel organise la promotion d'un réplica et la reconfiguration des autres réplicas. Les clients du dispatcher utilisent la découverte Sentinel (`master_for`) pour retrouver le primaire au lieu de figer son adresse.

La réplication Redis est asynchrone. AOF améliore la persistance locale, mais n'élimine pas le risque de perte des dernières écritures non répliquées lors d'une promotion. La file doit donc faire l'objet de tests après bascule.

## 6. Haute disponibilité du dispatcher

Deux instances (`dispatcher-a` et `dispatcher-b`) exécutent le même programme. Une élection Redis utilise la clé `dispatcher:leader` :

- acquisition atomique avec `SET NX` et un TTL de 10 secondes ;
- renouvellement toutes les 3 secondes ;
- scripts Lua qui vérifient l'identifiant du propriétaire avant de renouveler ou supprimer le verrou ;
- passage en passif lorsqu'une instance perd le verrou ou ne peut plus le renouveler dans le délai prévu.

Seul le dispatcher actif démarre les serveurs gRPC et TCP. Le passif ne fournit pas ces sockets ; le Nginx `nlb-dispatcher` essaie l'autre upstream lorsqu'une connexion échoue. Il résout les noms dynamiquement et peut donc redémarrer même si un dispatcher est arrêté. À l'élection, le service réactive aussi sa file de jobs.

Si Redis devient inaccessible, un dispatcher qui ne peut plus confirmer son verrou doit s'abstenir de rester actif. Ce choix réduit le risque de deux producteurs/consommateurs actifs, mais implique une indisponibilité temporaire lorsque le service Redis est en cours de bascule.

## 7. Reprise des jobs par les workers

Les workers utilisent Redis Streams et un groupe de consommateurs nommé `workers`.

- Un worker envoie un heartbeat toutes les 10 secondes.
- Un message sans heartbeat depuis 30 secondes peut être repris par un autre worker avec `XAUTOCLAIM`.
- Le long polling est limité à 20 secondes et les lectures du dispatcher sont interrompues régulièrement pour vérifier qu'il est toujours actif.
- Le nombre maximal de tentatives est fixé à 3.
- Les erreurs marquées comme réessayables peuvent réinscrire un job ; les autres deviennent `failed`.

La reprise est conçue pour être rejouable : l'objet S3 possède une clé déterministe et la mise à jour de `pdf_path` est idempotente au niveau de la valeur. Il reste nécessaire de vérifier les cas où un worker termine le dépôt du PDF mais perd la connexion avant l'acquittement du job.

En complément, l'API recherche toutes les 30 secondes les commandes payées sans PDF, par lots de 100. Cette boucle récupère les soumissions absentes et restaure un `pdf_path` perdu lorsque le job est déjà terminé. Elle ne remet pas en file un job en échec tant qu'il est conservé dans Redis.

### Purge

Le dispatcher actif purge Redis à son élection, puis toutes les 10 minutes :

- un job `completed` ou `failed` est supprimé après 7 jours. Si la commande n'a toujours pas de PDF, l'API soumet alors un nouveau job ;
- les messages déjà acquittés sont retirés du stream, sans jamais dépasser le plus ancien message en cours ou en attente ;
- les workers disparus depuis 24 heures, sans job en cours, sont retirés du groupe.

## 8. Stockage des billets

Quatre services RustFS partagent la configuration de cluster et exposent chacun leur propre volume Docker. La configuration annonce un ensemble d'erasure coding de quatre disques. Un Nginx frontal utilise `least_conn` pour distribuer les requêtes S3 et peut réessayer une requête sur un autre upstream en cas d'erreur ou de timeout.

Cette configuration fournit plusieurs processus et volumes de données. Le nombre exact de pannes de nœuds tolérées, les conditions de lecture/écriture et le comportement pendant une reconstruction doivent être vérifiés expérimentalement avec la version de RustFS utilisée. Il ne faut pas déduire une garantie de tolérance à la panne d'un simple comptage des conteneurs.

## 9. Limites de disponibilité à connaître

1. **Un seul hôte Docker :** la panne de la machine, du noyau, du moteur Docker ou du disque peut arrêter tous les composants.
2. **Répartiteurs uniques :** `public-entry`, `postgres-router` et le proxy `rustfs` sont des points de passage uniques dans ce Compose. Les trois NLB sont doublés.
3. **Réplication asynchrone :** PostgreSQL et Redis peuvent perdre les toutes dernières écritures non répliquées lors d'une bascule.
4. **Stockage et sauvegardes :** la réplication ou l'erasure coding ne remplacent pas une sauvegarde indépendante, versionnée et testée.
5. **Supervision simple :** Prometheus, Grafana et cAdvisor ne sont pas redondés.
6. **Capacité :** un réplica peut absorber la panne d'un pair, mais pas nécessairement la charge maximale initialement prévue pour tout le cluster.
7. **RTO/RPO non certifiés :** aucun objectif contractuel de temps de reprise ou de perte de données n'est fourni. Il doit être mesuré et documenté.

## 10. Vérification

Les bascules réelles sont à effectuer sur un environnement de test, avec des données synthétiques et une sauvegarde disponible. Les procédures pas à pas, critères d'acceptation et zones à mesurer se trouvent dans [Tests de haute disponibilité](tests-haute-dispo.md).
