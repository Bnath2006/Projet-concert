# Encore — Plateforme de billetterie de concerts

Encore est une application web de billetterie permettant de consulter des concerts, de sélectionner des billets, de créer un compte et de suivre ses commandes. Après confirmation d'une commande, un traitement asynchrone produit les billets au format PDF et les stocke dans un service compatible S3.

Le dépôt contient l'interface web, l'API, les services de traitement et l'infrastructure nécessaire à leur exécution avec Docker Compose.

## Fonctionnalités

- Consultation des événements et des types de billets.
- Affichage des prix et des quantités disponibles.
- Cache Redis partagé entre les instances API pour les événements et les billets, avec repli PostgreSQL si Redis est indisponible.
- Inscription, connexion et gestion d'une session utilisateur.
- Panier et création de commandes ; le stock d'une commande impayée est libéré après 15 minutes.
- Simulation de l'étape de paiement : aucune transaction bancaire réelle n'est effectuée.
- Génération asynchrone des billets PDF, avec un QR code signé par billet, et téléchargement depuis la page de commande.
- Opérations de gestion réservées aux comptes administrateurs (voir [Créer un administrateur](docs/deploiement.md#créer-un-administrateur)).
- Les événements non publiés (`draft`, etc.) ne sont visibles que des administrateurs, et leurs billets ne sont pas en vente.

## Technologies principales

| Domaine | Technologies |
|---|---|
| Interface web | HTML, CSS, JavaScript |
| API | Python, FastAPI, Uvicorn |
| Base de données | PostgreSQL, asyncpg |
| Haute disponibilité PostgreSQL | Patroni, etcd |
| File de tâches | Redis, Redis Sentinel |
| Communication | HTTP/REST, gRPC, TCP/JSON |
| Stockage des PDF | RustFS, API compatible S3 |
| Répartition de charge | Nginx |
| Exécution | Docker, Docker Compose |
| Supervision | Prometheus, Grafana, cAdvisor |
| Tests | pytest |

## Démarrage rapide

### Prérequis

- Docker Engine ;
- le plugin Docker Compose (`docker compose`) ;
- Git.

### 1. Cloner le projet

```bash
git clone https://github.com/Bnath2006/Projet-concert.git
cd Projet-concert
```

### 2. Créer le fichier `.env`

Créer un fichier `.env` à la racine du dépôt avec les secrets obligatoires :

```dotenv
POSTGRES_PASSWORD=remplacer_par_un_secret_long
REDIS_PASSWORD=remplacer_par_un_secret_long
JWT_SECRET=remplacer_par_une_cle_aleatoire_d_au_moins_32_octets
TICKET_SECRET=remplacer_par_une_autre_cle_d_au_moins_32_octets
RUSTFS_SECRET_KEY=remplacer_par_un_secret_long
GRAFANA_ADMIN_PASSWORD=remplacer_par_un_secret_long
```

Les valeurs ci-dessus sont des exemples de structure, pas des secrets à utiliser. Générer des valeurs longues, aléatoires et distinctes. Ne jamais committer le fichier `.env`. Conserver la même valeur de `TICKET_SECRET` : la changer invalide les QR codes déjà émis.

### 3. Vérifier la configuration et démarrer

```bash
docker compose config -q
docker compose up -d --build
```

Le premier lancement peut être plus long que les suivants : PostgreSQL, etcd, Redis, RustFS et les autres services doivent initialiser leur état et vérifier leurs dépendances.

### 4. Consulter l'application

| Service | Adresse locale |
|---|---|
| Application Encore | http://localhost:8080 |
| Documentation interactive de l'API | http://localhost:8080/api/docs |
| Grafana | http://localhost:3001 |

Grafana utilise `GRAFANA_ADMIN_USER` (valeur par défaut : `admin`) et `GRAFANA_ADMIN_PASSWORD`. Seule l'application est publique : le port `8080` (variable `FRONTEND_PORT`) écoute sur toutes les interfaces. Les autres ports publiés (Grafana, PostgreSQL, Redis, RustFS) sont liés à `127.0.0.1`.

## Organisation du dépôt

```text
.
├── api/                    # API FastAPI et routes REST
├── dispatcher/             # Distribution des tâches, gRPC et TCP
├── frontend/               # Interface web
├── monitoring/             # Prometheus et configuration Grafana
├── postgres/               # Patroni et routeur PostgreSQL
├── redis/                  # Initialisation des instances Sentinel
├── rustfs/                 # Répartiteur du stockage S3
├── storage/                # Scripts SQL d'initialisation
├── test/                   # Tests automatisés
├── worker/                 # Traitement des tâches et génération PDF
├── docs/                   # Documentation technique
└── docker-compose.yaml     # Orchestration de l'environnement
```

## Documentation

Les documents techniques détaillent le fonctionnement de l'infrastructure et les procédures d'exploitation :

- [Architecture technique](docs/architecture.md)
- [Haute disponibilité](docs/haute-disponibilite.md)
- [Redondance](docs/redondance.md)
- [Déploiement](docs/deploiement.md)
- [Monitoring et supervision](docs/monitoring.md)
- [Tests de haute disponibilité](docs/tests-haute-dispo.md)

## Commandes Docker utiles

```bash
# État des conteneurs
docker compose ps

# Journaux de tous les services
docker compose logs -f

# Journaux d'un service
docker compose logs -f api

# Redémarrer un service
docker compose restart api

# Arrêter les conteneurs en conservant les volumes
docker compose down
```

**Attention :** `docker compose down -v` supprime également les volumes Docker déclarés et donc les données persistées (base, file Redis, stockage, métriques Grafana, etc.). À ne lancer que si cette suppression est intentionnelle.

## Tests

Les tests automatisés se trouvent dans `test/`. Avec un environnement Python compatible avec les dépendances du projet :

```bash
python -m pip install -r test/requirements.txt
python -m pytest -q test/
```

Les tests unitaires ne remplacent pas les essais de bascule sur une infrastructure multi-conteneurs. Les scénarios de panne, lancés par `test/test_HA.py`, sont décrits dans [Tests de haute disponibilité](docs/tests-haute-dispo.md).

## Points d'attention

- Le paiement est simulé ; aucun prestataire bancaire n'est intégré.
- Les mots de passe et secrets doivent être remplacés par des valeurs propres à chaque environnement.
- L'environnement Docker Compose fourni est principalement un déploiement sur un hôte. Multiplier les conteneurs sur ce même hôte ne protège pas contre la panne de la machine ou de son stockage.
- Prévoir des sauvegardes testées de PostgreSQL et des objets RustFS avant une utilisation avec des données importantes.


