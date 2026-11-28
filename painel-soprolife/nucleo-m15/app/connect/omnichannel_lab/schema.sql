-- Aplicar apenas no banco PostgreSQL descartável do laboratório, após alembic upgrade head.
CREATE TABLE IF NOT EXISTS omni_session (
 cookie text PRIMARY KEY, csrf text NOT NULL, origin text NOT NULL, subject text UNIQUE NOT NULL, sender text UNIQUE NOT NULL,
 expires timestamptz NOT NULL, granted_at timestamptz NOT NULL DEFAULT now(),
 notice text NOT NULL DEFAULT 'atendimento-v1', closed_at timestamptz
);
CREATE TABLE IF NOT EXISTS omni_quota (
 bucket text PRIMARY KEY, expires timestamptz NOT NULL, used integer NOT NULL
);
CREATE INDEX IF NOT EXISTS omni_quota_expiry ON omni_quota(expires, bucket);
CREATE TABLE IF NOT EXISTS omni_accept (
 seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 delivery text UNIQUE NOT NULL REFERENCES connect_outbox(id) ON DELETE CASCADE
);
