# Architecture technique

## 1. Présentation générale

Encore est une application de billetterie composée d'une interface web, d'une API REST, d'une base PostgreSQL, d'un service de distribution des tâches et de workers chargés de produire les billets PDF. Les objets PDF sont déposés dans RustFS, un stockage exposant une interface compatible S3.

L'environnement est assemblé par `docker-compose.yaml`. Les services sont répartis en réseaux Docker dédiés afin de limiter les communications aux composants qui en ont besoin : réseau applicatif, réseau PostgreSQL, réseau Redis, réseau RustFS et réseau de supervision.

Cette architecture sépare le traitement synchrone des requêtes utilisateurs du traitement asynchrone des billets. Une requête de commande n'a donc pas besoin d'attendre la production du PDF pour être enregistrée.

## 2. Vue d'ensemble des composants

| Composant | Rôle | Implémentation observée |
|---|---|---|
| `frontend` | Interface présentée au navigateur | HTML, CSS, JavaScript servis par Nginx ; 2 réplicas configurés |
| `public-entry` | Détient l'adresse et le port `8080` publics partagés par les NLB publics | Conteneur inactif (`sleep`), sans traitement de trafic |
| `frontend-nlb` | NLB public (2 réplicas) : point d'entrée et équilibrage vers le frontend | Nginx `stream` (TCP, couche 4), port hôte `8080` par défaut |
| `api` | Authentification, événements, billets et commandes | FastAPI/Uvicorn ; 2 réplicas configurés ; cache partagé via Redis Sentinel |
| `api-nlb` | NLB privé (2 réplicas) : répartition des connexions vers l'API | Nginx `stream` (TCP, couche 4), réseau interne |
| `postgres-router` | Dirige les connexions SQL vers le primaire Patroni | HAProxy en mode TCP, port `5432` |
| `postgres` et `postgres-replica` | Stockage relationnel et réplication | PostgreSQL 17 piloté par Patroni |
| `etcd-1`, `etcd-2`, `etcd-3` | DCS utilisé par Patroni | Cluster etcd à 3 membres |
| `dispatcher-a`, `dispatcher-b` | Admission, suivi et distribution des tâches | Python, gRPC et TCP ; élection actif/passif |
| `nlb-dispatcher` | Point de passage vers le dispatcher actif (2 réplicas) | Nginx `stream`, ports internes `50051` et `50052` |
| `redis-primary`, réplicas, Sentinels | File de jobs, cache API partagé et découverte du primaire | Redis 7, deux réplicas et trois Sentinels |
| `worker` | Génération des PDF | Python ; 3 réplicas configurés |
| `rustfs-node1` à `rustfs-node4` | Stockage distribué des fichiers | Quatre processus RustFS et volumes distincts |
| `rustfs` | Point d'accès S3 pour l'API et les workers | Nginx devant les nœuds RustFS |
| Prometheus, Grafana, cAdvisor | Collecte et visualisation des métriques | Monitoring interne, Grafana publié sur le port `3001` |

## 3. Schéma logique

```mermaid
flowchart TB
    U[Utilisateur / navigateur] --> FN[public-entry + 2 frontend-nlb]
    FN --> F1[frontend : instance 1]
    FN --> F2[frontend : instance 2]
    F1 --> AN[api-nlb : 2 Nginx]
    F2 --> AN
    AN --> A1[API FastAPI 1]
    AN --> A2[API FastAPI 2]
    A1 --> PR[postgres-router]
    A2 --> PR
    A1 -->|découverte du primaire| S[Redis Sentinel : 3 membres]
    A2 -->|découverte du primaire| S
    A1 -->|lecture / écriture du cache| R[Redis primaire + réplicas]
    A2 -->|lecture / écriture du cache| R
    PR --> P1[PostgreSQL / Patroni]
    PR --> P2[PostgreSQL replica / Patroni]
    P1 <-->|réplication WAL| P2
    P1 --> E[etcd : 3 membres]
    P2 --> E
    A1 --> DN[nlb-dispatcher : 2 Nginx]
    A2 --> DN
    DN --> D1[dispatcher-a]
    DN --> D2[dispatcher-b]
    D1 --> R
    D2 --> R
    S -->|surveillance et bascule| R
    W1[worker 1] --> DN
    W2[worker 2] --> DN
    W3[worker 3] --> DN
    W1 --> PR
    W2 --> PR
    W3 --> PR
    W1 --> RS[rustfs : proxy Nginx]
    W2 --> RS
    W3 --> RS
    A1 --> RS
    A2 --> RS
    RS --> N1[RustFS 1]
    RS --> N2[RustFS 2]
    RS --> N3[RustFS 3]
    RS --> N4[RustFS 4]
    M[Prometheus] --> G[Grafana]
    C[cAdvisor] --> M
    R -->|profondeur de la file| MX[dispatcher-metrics]
    MX --> M
```

Le schéma représente les relations logiques. Il ne signifie pas que chaque service est réparti sur une machine physique différente : Docker Compose lance les conteneurs sur l'hôte qui exécute le projet.

## 4. Parcours fonctionnels

### 4.1 Consultation des événements

1. Le navigateur charge les ressources statiques auprès de `frontend-nlb`.
2. Le frontend appelle les routes `/api/`.
3. Nginx dans chaque conteneur frontend transmet ces requêtes à `api-nlb`.
4. `api-nlb` distribue les connexions TCP vers les instances FastAPI.
5. Pour les événements et les billets, l'API consulte le cache Redis partagé, dont le primaire est découvert via Sentinel. En cas d'absence ou d'indisponibilité du cache, elle lit PostgreSQL via `postgres-router` et met en cache le résultat.

Les routes principales sont regroupées sous `/events`, `/tickets`, `/users` et `/orders`. L'application utilise une navigation côté client fondée sur les fragments d'URL.

### 4.2 Authentification et autorisations

L'inscription crée un compte avec le rôle `user`. Le mot de passe est dérivé avec `scrypt` et stocké sous forme de hash salé. L'inscription ou la connexion renvoie un jeton JWT signé en HS256.

Le jeton contient notamment l'identifiant utilisateur et son rôle. Sa durée de validité est de 1 800 secondes (30 minutes). Les routes protégées contrôlent le jeton et vérifient que le rôle associé correspond toujours à celui enregistré en base. Les routes d'administration exigent le rôle `admin`.

### 4.3 Création d'une commande

La création de commande est exécutée dans une transaction PostgreSQL. Les lignes de billets concernées sont verrouillées avec `SELECT ... FOR UPDATE`, puis le stock restant est vérifié. Si le stock est suffisant, la commande et ses lignes sont créées et les quantités vendues sont incrémentées dans la même transaction.

Ce verrouillage évite que deux transactions concurrentes vendent simultanément les dernières unités d'un même type de billet. L'étape de paiement de l'interface est une simulation : elle ne communique pas avec un établissement bancaire.

Une commande non payée au bout de 15 minutes (`ORDER_EXPIRATION_MINUTES`) passe au statut `expired` et ses billets sont remis en vente. Chaque API lance ce contrôle toutes les 60 secondes ; `FOR UPDATE SKIP LOCKED` évite qu'une commande soit traitée deux fois ou expirée pendant son paiement. Le contrôle étant périodique, l'expiration peut survenir jusqu'à une minute après le délai.

### 4.4 Génération asynchrone d'un billet

Après la simulation de paiement, l'API demande au dispatcher de créer un job au moyen de gRPC. Le contrat est défini dans `dispatcher/proto/dispatcher.proto` et expose notamment `SubmitJob`, `GetJobStatus` et `GetOrderJobStatus`.

Le dispatcher enregistre le job dans un Redis Stream nommé `ticket_jobs`, associé au groupe de consommateurs `workers`. Les workers interrogent le dispatcher via TCP, dans un protocole JSON où chaque échange utilise une connexion et une ligne terminée par `\n`.

Un worker :

1. récupère un job et démarre un heartbeat périodique ;
2. lit les lignes de commande et les informations du concert depuis PostgreSQL ;
3. vérifie que la commande est à l'état `paid` ;
4. génère un PDF : une page récapitulative, puis une page par billet avec son QR code ;
5. dépose le fichier dans le bucket `tickets` de RustFS ;
6. enregistre la clé de l'objet dans `commandes.pdf_path` ;
7. signale la réussite au dispatcher afin que le message soit acquitté.

La clé S3 est déterministe : `tickets/order_<id_commande>.pdf`. Rejouer le traitement pour la même commande remplace donc le même objet au lieu de créer une succession de fichiers distincts.

Le QR code contient le numéro du billet et sa signature HMAC-SHA256 tronquée à 80 bits : `42-1-1:SIGNATURE`. La signature dépend de `TICKET_SECRET`, connu des seuls workers : un numéro deviné ou modifié ne correspond plus à sa signature. Changer `TICKET_SECRET` invalide les billets déjà émis. La signature n'empêche pas de copier un billet authentique, et l'application ne fournit pas encore de contrôle à l'entrée.

### 4.5 Reprise des commandes payées

Chaque instance API démarre une tâche de reprise. Toutes les 30 secondes, elle recherche par lots de 100 les commandes `paid` sans `pdf_path` et soumet leur identifiant au dispatcher. La soumission Redis est atomique et dédupliquée par identifiant de commande.

Ce mécanisme répare une demande qui n'aurait pas été transmise au dispatcher. Si le job est déjà terminé mais que `pdf_path` manque (écriture perdue lors d'une bascule PostgreSQL), le lien est restauré depuis Redis. Il ne réinitialise pas un job `failed` tant que celui-ci est conservé dans Redis (7 jours, voir la purge dans [Haute disponibilité](haute-disponibilite.md)) ; il en soumet ensuite un nouveau.

## 5. Communications et ports

| Flux | Port | Usage |
|---|---:|---|
| Navigateur vers frontend | `8080` sur l'hôte | HTTP, point d'entrée public (toutes les interfaces) |
| API interne | `8000` | HTTP entre Nginx et FastAPI |
| API vers dispatcher | `50051` | gRPC, via `nlb-dispatcher` |
| Worker vers dispatcher | `50052` | TCP/JSON, via `nlb-dispatcher` |
| PostgreSQL | `5432` | SQL, via `postgres-router` |
| API Patroni | `8008` | API de santé et de rôle, réseau interne |
| Redis | `6379` | File et état des jobs, cache de l'API, verrou du dispatcher |
| Redis Sentinel | `26379` | Découverte du primaire Redis |
| RustFS S3 | `9000` | API objet compatible S3 |
| Métriques dispatcher | `9100` | Endpoint Prometheus interne |
| Prometheus | `9090` | Interface interne de collecte |
| Grafana | `3001` sur l'hôte | Interface locale de visualisation |

Les ports des bases, du stockage et de la supervision ne sont pas tous publiés sur l'hôte. Seuls les ports explicitement déclarés dans Compose sont accessibles depuis celui-ci.

## 6. Réseaux Docker

| Réseau | Type | Composants concernés | Finalité |
|---|---|---|---|
| `public` | Bridge, accès externe | `public-entry` (partagé avec `frontend-nlb`) | Point d'entrée public (port 8080 publié) |
| `frontend-net` | Interne (`internal: true`) | `public-entry` (partagé avec `frontend-nlb`), `frontend`, `api-nlb` | Échanges entre le frontend et le NLB API |
| `api-net` | Interne (`internal: true`) | `api-nlb`, `api` | Échanges entre le NLB API et les instances de l'API |
| `backend-net` | Interne (`internal: true`) | `api`, `worker`, `nlb-dispatcher`, `dispatcher-a`, `dispatcher-b`, `postgres-router`, `rustfs` (proxy), `rustfs-legacy` | Échanges applicatifs backend (jobs, base, stockage) |
| `postgres-ha-network` | Bridge | `postgres`, `postgres-replica`, `etcd-1` à `etcd-3`, `postgres-router`, `prometheus` | Réplication et coordination de la base, collecte des métriques |
| `redis-network` | Bridge (sous-réseau `10.77.0.0/24`) | `redis-primary`, `redis-replica-1`, `redis-replica-2`, `redis-sentinel-1` à `3`, `dispatcher-a`, `dispatcher-b`, `dispatcher-metrics`, `api` | File de jobs, élection du dispatcher et cache partagé des API |
| `rustfs-network` | Bridge | `rustfs` (proxy), `rustfs-node1` à `rustfs-node4` | Réseau du stockage objet |
| `monitoring-network` | Bridge | `prometheus`, `grafana`, `cadvisor`, `dispatcher-metrics` | Collecte et consultation des métriques |

Le cloisonnement est logique et repose sur les réseaux Docker. Il ne remplace pas un filtrage réseau d'infrastructure, du chiffrement TLS entre services ou une séparation physique des hôtes.

## 7. Choix de conception et limites

- **Traitement asynchrone :** la génération PDF est séparée du chemin de réponse HTTP et peut être reprise par un autre worker.
- **Transaction sur le stock :** la commande, ses lignes et la mise à jour des quantités vendues sont cohérentes au niveau transactionnel.
- **Déduplication :** les requêtes de création utilisent des identifiants de reprise en base ; les jobs sont dédupliqués par commande dans Redis ; le nom de l'objet PDF est déterministe.
- **NLB en couche 4 :** les trois NLB répartissent des connexions TCP sans lire le HTTP. Le routage `/api/` (couche 7) est fait par le Nginx du frontend.
- **Visibilité :** seuls les événements `published` sont publics et en vente ; les autres sont réservés aux administrateurs.
- **Découverte dynamique :** les Nginx utilisent le DNS Docker et un rafraîchissement périodique des adresses des services.
- **Pas de paiement réel :** le statut de paiement correspond à une simulation de l'application.
- **Pas de déploiement multi-hôte fourni :** la topologie Compose ne distribue pas automatiquement les services entre plusieurs machines.
- **Réplication PostgreSQL asynchrone :** la configuration fournie n'active pas explicitement un mode de réplication synchrone ; une bascule ne constitue donc pas une garantie de perte de données nulle.
- **Sauvegardes à organiser :** les volumes sont persistants, mais la persistance des volumes ne constitue pas une sauvegarde.

## 8. Fichiers de référence

- `docker-compose.yaml` : services, réseaux, volumes, dépendances et contrôles de santé.
- `api/main.py` et `api/routes/` : démarrage de l'API et routes REST.
- `api/recovery.py` et `api/expiration.py` : reprise des commandes sans PDF et expiration des commandes impayées.
- `api/cache.py` : client Redis Sentinel, sérialisation JSON, expiration et invalidation du cache partagé.
- `dispatcher/src/` et `dispatcher/proto/dispatcher.proto` : élection, file de jobs et protocoles.
- `worker/` : récupération des commandes, génération et dépôt des PDF ; `worker/ticket_code.py` signe les QR codes.
- `postgres/patroni/` et `postgres/haproxy/` : PostgreSQL, Patroni et routage du primaire.
- `redis/sentinel-entrypoint.sh` : configuration des Sentinels.
- `rustfs/nginx.conf` : répartition des requêtes S3.
- `monitoring/` : collecte Prometheus et tableaux de bord Grafana.
