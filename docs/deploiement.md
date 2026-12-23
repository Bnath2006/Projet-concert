# Déploiement de l'application

## 1. Périmètre

Le déploiement fourni repose sur Docker Compose. Il construit les images applicatives depuis le dépôt et démarre les services de données, de distribution des tâches, de stockage et de supervision.

Les commandes ci-dessous sont prévues pour un environnement Linux, macOS ou Windows avec Docker Engine/Desktop et le plugin Compose. Les chemins et commandes de sauvegarde peuvent demander une adaptation au système utilisé.

## 2. Prérequis

- Docker Engine ou Docker Desktop en fonctionnement ;
- Docker Compose v2 (`docker compose`) ;
- Git ;
- espace disque suffisant pour les images, volumes PostgreSQL, Redis, etcd, RustFS et métriques ;
- ports locaux disponibles : `8080`, `5432`, `6379`, `3001` et `9000` par défaut.

Le projet utilise des images basées notamment sur Python 3.12, PostgreSQL 17, Redis 7 et Nginx. La version effective des images est déterminée par les tags présents dans `docker-compose.yaml` et les Dockerfiles.

## 3. Récupération du code

```bash
git clone https://github.com/Bnath2006/Projet-concert.git
cd Projet-concert
```

Vérifier que le fichier `docker-compose.yaml` et les répertoires `api/`, `frontend/`, `dispatcher/`, `worker/`, `postgres/`, `redis/`, `rustfs/` et `monitoring/` sont présents.

## 4. Configuration des secrets

Créer `.env` à la racine du projet. Les variables sans valeur par défaut doivent être définies, sinon Compose arrête la résolution de la configuration.

```dotenv
POSTGRES_PASSWORD=choisir_un_secret_postgres
REDIS_PASSWORD=choisir_un_secret_redis
JWT_SECRET=choisir_une_cle_jwt_d_au_moins_32_octets
TICKET_SECRET=choisir_une_autre_cle_d_au_moins_32_octets
RUSTFS_SECRET_KEY=choisir_un_secret_rustfs
GRAFANA_ADMIN_PASSWORD=choisir_un_secret_grafana
```

Utiliser des secrets différents, aléatoires et propres à l'environnement. Pour générer une valeur robuste avec Python, notamment pour `JWT_SECRET` et `TICKET_SECRET` :

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

`TICKET_SECRET` signe les QR codes des billets. Il doit rester identique : le changer invalide les billets déjà émis.

Ne pas ajouter `.env` au dépôt. Le fichier doit rester accessible au processus Compose, mais protégé des utilisateurs non autorisés.

### Variables facultatives

| Variable | Valeur par défaut | Description |
|---|---|---|
| `POSTGRES_DB` | `concert` | Base PostgreSQL |
| `POSTGRES_USER` | `concert` | Utilisateur PostgreSQL |
| `POSTGRES_PORT` | `5432` | Port hôte du routeur PostgreSQL |
| `REDIS_PORT` | `6379` | Port hôte de Redis primaire |
| `FRONTEND_PORT` | `8080` | Port hôte de l'application web |
| `ORDER_EXPIRATION_MINUTES` | `15` | Délai avant libération du stock d'une commande impayée |
| `GRAFANA_PORT` | `3001` | Port hôte de Grafana |
| `GRAFANA_ADMIN_USER` | `admin` | Identifiant administrateur Grafana |
| `RUSTFS_PORT` | `9000` | Port hôte du point d'accès RustFS |
| `RUSTFS_ACCESS_KEY` | `concertadmin` | Identifiant d'accès S3 RustFS |
| `RUSTFS_LOG_LEVEL` | `warn` | Niveau de journalisation RustFS |

`POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `JWT_SECRET`, `TICKET_SECRET`, `RUSTFS_SECRET_KEY` et `GRAFANA_ADMIN_PASSWORD` sont exigés par les services qui en dépendent.

Les deux instances FastAPI utilisent le cache Redis partagé via les Sentinels `redis-sentinel-1:26379`, `redis-sentinel-2:26379` et `redis-sentinel-3:26379`, avec le groupe `concert-master`. Compose transmet `REDIS_SENTINELS`, `REDIS_MASTER_NAME` et `REDIS_PASSWORD` aux API et les connecte à `redis-network`. Les deux premières valeurs sont définies dans Compose ; seul le mot de passe doit être fourni dans `.env`.

Le TTL est de 60 secondes pour les événements et de 5 secondes pour les billets. Si Redis est indisponible, les requêtes continuent depuis PostgreSQL.

## 5. Validation et démarrage

Avant de créer les conteneurs, vérifier que le fichier Compose est valide et que toutes les variables obligatoires sont présentes :

```bash
docker compose config -q
```

Construire les images applicatives et démarrer l'ensemble :

```bash
docker compose up -d --build
```

Lors d'une mise à jour depuis une version où `frontend-nlb` publiait lui-même le port 8080, exécuter d'abord `docker compose down` (sans `-v`, les données sont conservées) pour libérer ce port. Ajouter aussi `TICKET_SECRET` au `.env` s'il n'y figure pas encore.

Suivre ensuite l'état des services :

```bash
docker compose ps
docker compose logs -f
```

Le premier démarrage initialise le cluster etcd, Patroni/PostgreSQL, les instances Redis, les nœuds RustFS et les volumes. Il faut attendre que les healthchecks passent avant de tester les parcours utilisateurs.

## 6. Points d'accès

| Service | Adresse depuis l'hôte | Exposition |
|---|---|---|
| Application web | `http://localhost:8080` | Publique : toutes les interfaces |
| Documentation FastAPI | `http://localhost:8080/api/docs` | Transmise par le proxy frontend |
| Grafana | `http://localhost:3001` | `127.0.0.1` par défaut |
| Routeur PostgreSQL | `127.0.0.1:5432` | TCP local |
| Redis primaire (adresse de service initiale) | `127.0.0.1:6379` | TCP local ; après bascule, vérifier la découverte Sentinel |
| Point d'accès RustFS | `127.0.0.1:9000` | API S3 locale |

Les ports de l'API, des dispatchers, des Sentinels, de Prometheus, d'etcd et de Patroni restent internes au réseau Docker dans la configuration fournie. Ne pas publier ces ports sur toutes les interfaces sans une étude de sécurité.

## 7. Démarrage et initialisation des données

Les scripts SQL de `storage/postgres-cluster/` sont montés dans le conteneur PostgreSQL sous `/docker-entrypoint-initdb.d`. Le script de post-bootstrap Patroni les exécute lors de l'initialisation du cluster : création du schéma, données de démonstration et rôles, selon les fichiers présents.

Cette initialisation n'est pas un mécanisme de migration général à rejouer à chaque redémarrage. Avec un volume PostgreSQL déjà initialisé, les scripts d'initialisation ne sont normalement pas rejoués. L'API applique également la migration `004_api_request_keys.sql` à son démarrage.

Ne pas supprimer les volumes pour « relancer les migrations » sans avoir sauvegardé les données et compris les conséquences : `docker compose down -v` détruit les volumes déclarés.

### Créer un administrateur

L'inscription crée toujours un compte `user`. Pour promouvoir un compte existant, ouvrir `psql` sur le primaire via le routeur :

```bash
docker compose exec postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -h postgres-router -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Puis exécuter :

```sql
UPDATE users SET role = 'admin' WHERE email = 'adresse@example.com';
```

Se reconnecter ensuite : l'ancien jeton est refusé dès que le rôle change.

## 8. Mise à l'échelle

Le Compose configure deux réplicas pour `api` et `frontend`, et trois pour `worker`. Pour augmenter temporairement ces nombres, utiliser par exemple :

```bash
docker compose up -d --scale api=3 --scale frontend=3 --scale worker=4
```

Vérifier le résultat avec :

```bash
docker compose ps
```

La mise à l'échelle augmente le nombre de processus, mais n'ajoute pas de capacité physique si tous les conteneurs restent sur la même machine. Vérifier également la mémoire, le CPU, les connexions PostgreSQL et la capacité du stockage avant d'augmenter les réplicas.

Les deux dispatchers, les deux instances PostgreSQL, les trois membres etcd, les trois Sentinels et les quatre nœuds RustFS sont définis individuellement dans Compose : leur nombre ne doit pas être modifié comme celui d'un simple service stateless sans revoir leurs mécanismes de quorum et de données.

## 9. Exploitation courante

```bash
# État des conteneurs
docker compose ps

# Journaux de tous les services
docker compose logs -f

# Journaux ciblés
docker compose logs -f api
docker compose logs -f postgres-router
docker compose logs -f dispatcher-a dispatcher-b
docker compose logs -f worker

# Redémarrage d'un service
docker compose restart api

# Reconstruire puis remplacer les instances applicatives
docker compose up -d --build api frontend worker

# Arrêter les conteneurs sans supprimer les volumes
docker compose down
```

Pour arrêter un seul conteneur répliqué pendant un test, identifier d'abord son identifiant avec `docker compose ps -q api` ou `docker compose ps -q worker`, puis utiliser `docker stop <id_conteneur>` sur l'instance de test ciblée.

## 10. Persistance et sauvegardes

Les volumes nommés du Compose comprennent notamment :

- PostgreSQL : `postgres_data`, `postgres_replica_data` ;
- etcd : `etcd_1_data`, `etcd_2_data`, `etcd_3_data` ;
- Redis : volumes du primaire, des deux réplicas et des trois Sentinels ;
- RustFS : un volume par nœud ;
- Prometheus et Grafana : volumes de données dédiés.

Un volume Docker protège contre la suppression accidentelle d'un conteneur, mais pas contre la panne du disque hôte, la destruction du volume ou une commande de suppression. Le dépôt ne fournit pas de chaîne de sauvegarde complète et automatisée pour toutes ces données.

Une sauvegarde logique PostgreSQL peut être réalisée depuis un membre qui accepte la lecture, en s'assurant que la connexion et les variables correspondent au cluster en cours. Sous Windows, la lancer dans Git Bash : la redirection `>` de PowerShell 5.1 change l'encodage du fichier.

```bash
docker compose exec -T postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > sauvegarde-postgres.sql
```

La restauration doit être faite vers un primaire PostgreSQL opérationnel et après vérification de la cible. La sauvegarde des fichiers RustFS doit être prévue séparément : un dump SQL ne contient pas les objets PDF. Les sauvegardes etcd, Redis et Grafana dépendent de la politique de reprise retenue pour chaque composant.

Il faut stocker les sauvegardes hors de l'hôte Docker, contrôler leur intégrité et effectuer régulièrement un exercice de restauration. Aucune sauvegarde n'est considérée comme valide avant qu'une restauration ait été testée.

## 11. Profil RustFS de migration

Le service `rustfs-legacy` est déclaré sous le profil Compose `rustfs-migration`. Il ne fait pas partie du démarrage standard. Il est destiné à une opération spécifique de migration ; ne pas le démarrer en même temps qu'un stockage actif sans suivre une procédure de migration et de vérification des données.

## 12. Sécurité et préparation à la production

Avant une mise à disposition sur un réseau autre que la machine locale :

1. remplacer tous les secrets d'exemple ;
2. vérifier les ports publiés et les règles de pare-feu ;
3. placer les accès HTTP derrière un TLS correctement configuré ;
4. protéger l'accès à Grafana et au stockage objet ;
5. mettre à jour volontairement les versions épinglées (dépendances Python, RustFS 1.0.7 référencé par son empreinte) ;
6. définir une politique de sauvegarde et une procédure de restauration ;
7. répartir les composants critiques sur des hôtes distincts si la disponibilité doit résister à la perte d'une machine ;
8. exécuter les tests de bascule avant toute mise en production.
