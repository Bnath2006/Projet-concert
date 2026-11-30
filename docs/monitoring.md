# Monitoring et supervision

## 1. Objectifs

La supervision fournie permet d'observer l'état des conteneurs, la consommation de ressources, l'activité de la file de tâches et certains éléments de l'état des clusters PostgreSQL et etcd. Elle s'appuie sur Prometheus pour collecter les métriques et Grafana pour les présenter.

La configuration est déclarative : la configuration Prometheus, la source de données Grafana et le tableau de bord sont montés depuis le dépôt. La supervision est utile pour diagnostiquer les incidents, mais elle ne garantit pas à elle seule la disponibilité des applications et ne remplace pas une plateforme d'alerting.

## 2. Composants de supervision

| Service | Fonction | Configuration |
|---|---|---|
| Prometheus | Collecte et stockage temporel des métriques | `monitoring/prometheus.yml`, rétention de 15 jours |
| cAdvisor | Mesures par conteneur Docker | CPU, mémoire, noms et labels ; collecteurs disque désactivés |
| dispatcher-metrics | Exposition de la profondeur d'attente de la file | Endpoint HTTP `/metrics` sur le port interne `9100` |
| Grafana | Tableaux de bord et exploration | Port hôte `3001`, dashboard provisionné |
| Patroni | Exposition d'indicateurs d'état et de rôle | Scraping des API REST sur le port `8008` |
| etcd | Métriques des membres du DCS | Scraping du port `2379` sur les trois membres |

Prometheus scrape les cibles toutes les 15 secondes (`scrape_interval: 15s`). La conservation des échantillons est configurée à 15 jours avec `--storage.tsdb.retention.time=15d`.

## 3. Flux de collecte

```mermaid
flowchart LR
    C[cAdvisor : 8080] --> P[Prometheus : 9090]
    X[dispatcher-metrics : 9100] --> P
    PA[Patroni postgres : 8008] --> P
    PB[Patroni replica : 8008] --> P
    E1[etcd-1 : 2379] --> P
    E2[etcd-2 : 2379] --> P
    E3[etcd-3 : 2379] --> P
    P --> G[Grafana : 3000 interne / 3001 hôte]
```

Les cibles sont déclarées dans `monitoring/prometheus.yml` :

- `prometheus` : Prometheus lui-même ;
- `cadvisor` : statistiques des conteneurs ;
- `concert-dispatcher` : métrique personnalisée de la file ;
- `patroni` : les deux endpoints REST Patroni ;
- `etcd` : les trois membres du DCS.

Prometheus et cAdvisor ne publient pas de port sur l'hôte dans la configuration fournie. Grafana est lié à `127.0.0.1:${GRAFANA_PORT:-3001}`.

## 4. Tableau de bord Grafana

Le tableau de bord provisionné est `Concert - Vue d'ensemble`, défini dans `monitoring/grafana/dashboards/concert-overview.json`. Il est sélectionné comme tableau de bord d'accueil.

Il présente notamment :

- le nombre de conteneurs actifs ;
- la consommation CPU et la mémoire de travail par conteneur ;
- le nombre de jobs en attente de prise en charge ;
- les leaders PostgreSQL et etcd observés ;
- les changements de rôles sur les dernières 24 heures.

L'historique des changements de rôle ne commence qu'à partir des premiers scrapes exploitables. Prometheus ne peut pas reconstruire rétroactivement les bascules qui se sont produites avant l'ajout ou le démarrage des cibles.

### Accès

L'interface est accessible par défaut à :

```text
http://127.0.0.1:3001
```

L'identifiant administrateur est configuré par `GRAFANA_ADMIN_USER` (valeur par défaut `admin`) et le mot de passe par `GRAFANA_ADMIN_PASSWORD`. Il faut définir ce dernier dans `.env` avant de partager l'hôte ou de modifier l'adresse d'écoute.

## 5. Métrique personnalisée de la file de tâches

Le service `dispatcher-metrics` expose :

```text
concert_jobs_waiting
```

Cette jauge représente le lag du groupe de consommateurs Redis Streams `workers` dans le stream `ticket_jobs`, c'est-à-dire les messages qui attendent encore d'être pris en charge selon l'information de lag fournie par Redis. Si le stream n'existe pas, l'exporter renvoie zéro ; si le groupe n'est pas présent, il utilise la longueur du stream.

Si Redis est indisponible ou si Redis ne permet pas de déterminer le lag, l'exporter renvoie HTTP 503. Prometheus marque alors la cible comme indisponible au lieu d'afficher une valeur zéro qui pourrait être interprétée à tort comme une file vide.

Cette métrique ne décrit pas à elle seule tous les états des jobs. Elle ne doit pas être confondue avec le nombre de jobs `processing`, le nombre de jobs `failed`, ni avec la durée de génération des billets.

Pour consulter les métriques depuis le réseau Docker :

```bash
docker compose exec prometheus wget -qO- http://dispatcher-metrics:9100/metrics
```

## 6. cAdvisor et mesures des conteneurs

cAdvisor reçoit des montages en lecture seule sur les informations système et les données Docker. La configuration désactive explicitement les collecteurs disque et disque I/O (`--disable_metrics=disk,diskIO`). Le commentaire de configuration indique que le socket containerd n'est pas exposé de manière compatible dans l'environnement Docker Desktop concerné.

Les métriques CPU, mémoire, noms des conteneurs et labels Compose restent disponibles. Il ne faut donc pas utiliser ce tableau de bord pour conclure à l'état de santé des disques ou à leur latence : ces indicateurs ne sont pas collectés par cette configuration.

## 7. Contrôles opérationnels

### État des conteneurs

```bash
docker compose ps
```

### Journaux des services critiques

```bash
docker compose logs -f api api-nlb
docker compose logs -f postgres postgres-replica postgres-router
docker compose logs -f redis-primary redis-replica-1 redis-replica-2 redis-sentinel-1 redis-sentinel-2 redis-sentinel-3
docker compose logs -f dispatcher-a dispatcher-b nlb-dispatcher worker
docker compose logs -f rustfs rustfs-node1 rustfs-node2 rustfs-node3 rustfs-node4
```

### État des cibles Prometheus

L'API HTTP Prometheus est interne au réseau Docker. Pour interroger la liste des cibles depuis le conteneur :

```bash
docker compose exec prometheus wget -qO- 'http://127.0.0.1:9090/api/v1/targets'
```

Vérifier que les cibles attendues sont présentes et que leur dernier scrape est réussi. Une cible `DOWN` peut indiquer un conteneur arrêté, un problème réseau, une dépendance indisponible ou un endpoint de métriques en erreur.

### État des clusters

Pour les rôles PostgreSQL, utiliser `patronictl` depuis un conteneur Patroni :

```bash
docker compose exec postgres patronictl -c /run/patroni.yml list
```

Pour le primaire Redis connu par Sentinel :

```bash
docker compose exec redis-sentinel-1 redis-cli -p 26379 SENTINEL get-master-addr-by-name concert-master
```

Ces contrôles complètent les graphiques : un tableau de bord ne remplace pas une vérification directe du rôle et de la capacité à lire/écrire.
