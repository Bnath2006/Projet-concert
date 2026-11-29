ALTER TABLE users
ADD COLUMN IF NOT EXISTS api_request_id UUID;

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_api_request_id
ON users (api_request_id)
WHERE api_request_id IS NOT NULL;

ALTER TABLE events
ADD COLUMN IF NOT EXISTS api_request_id UUID;

CREATE UNIQUE INDEX IF NOT EXISTS idx_events_api_request_id
ON events (api_request_id)
WHERE api_request_id IS NOT NULL;

ALTER TABLE commandes
ADD COLUMN IF NOT EXISTS api_request_id UUID;

CREATE UNIQUE INDEX IF NOT EXISTS idx_commandes_api_request_id
ON commandes (api_request_id)
WHERE api_request_id IS NOT NULL;
