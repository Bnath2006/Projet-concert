
-- 1. UTILISATEURS
CREATE TABLE users (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(150) NOT NULL,
    email VARCHAR(255) UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. EVENEMENTS
CREATE TABLE events (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    location VARCHAR(255),
    event_date TIMESTAMPTZ NOT NULL,
    status VARCHAR(30) DEFAULT 'draft',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 3. TICKETS (types de billets)
CREATE TABLE tickets (
    id BIGSERIAL PRIMARY KEY,
    event_id BIGINT NOT NULL REFERENCES events(id),
    name VARCHAR(100) NOT NULL,
    price NUMERIC(10,2) NOT NULL CHECK (price >= 0),
    quantity_total INTEGER NOT NULL CHECK (quantity_total >= 0),
    quantity_sold INTEGER NOT NULL DEFAULT 0,
    CHECK (quantity_sold >= 0 AND quantity_sold <= quantity_total)
);

-- 4. COMMANDES
CREATE TABLE commandes (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    total NUMERIC(10,2) NOT NULL CHECK (total >= 0),
    status VARCHAR(30) DEFAULT 'pending',
    pdf_path TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 5. LIGNES DE COMMANDE
CREATE TABLE lignes_commande (
    id BIGSERIAL PRIMARY KEY,
    commande_id BIGINT NOT NULL REFERENCES commandes(id),
    ticket_id BIGINT NOT NULL REFERENCES tickets(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price NUMERIC(10,2) NOT NULL CHECK (unit_price >= 0)
);

-- INDEX POUR ACCELERER LES RECHERCHES
CREATE INDEX idx_tickets_event ON tickets(event_id);
CREATE INDEX idx_commandes_user ON commandes(user_id);
CREATE INDEX idx_lignes_commande ON lignes_commande(commande_id);
