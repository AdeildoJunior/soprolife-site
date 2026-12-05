-- CONNECT-09-C. Installed explicitly in a disposable PostgreSQL database.
CREATE TABLE IF NOT EXISTS pix_lab_finance_scope (
    financial_entry_id varchar(36) PRIMARY KEY REFERENCES financial_entries(id),
    tenant text NOT NULL CHECK (tenant IN ('soprolife', 'eeglife')),
    CHECK (financial_entry_id ~ '^lab_fin_[A-Za-z0-9_-]+$'),
    UNIQUE (financial_entry_id, tenant)
);

CREATE TABLE IF NOT EXISTS pix_lab_charges (
    id uuid PRIMARY KEY,
    tenant text NOT NULL,
    financial_entry_id varchar(36) NOT NULL UNIQUE,
    txid varchar(32) NOT NULL UNIQUE,
    idempotency_key varchar(64) NOT NULL,
    snapshot char(64) NOT NULL,
    amount numeric(12,2) NOT NULL CHECK (amount > 0),
    destination varchar(64) NOT NULL,
    prepared_by varchar(64) NOT NULL,
    approved_by varchar(64),
    approved_at timestamptz,
    expires_at timestamptz,
    status text NOT NULL CHECK (status IN (
        'awaiting_approval', 'queued', 'active', 'uncertain', 'review', 'paid', 'expired'
    )),
    reason text,
    UNIQUE (tenant, idempotency_key),
    FOREIGN KEY (financial_entry_id, tenant) REFERENCES pix_lab_finance_scope(financial_entry_id, tenant),
    CHECK ((status = 'awaiting_approval' AND approved_by IS NULL AND approved_at IS NULL AND expires_at IS NULL)
        OR (status <> 'awaiting_approval' AND approved_by IS NOT NULL AND approved_by <> prepared_by
            AND approved_at IS NOT NULL AND expires_at IS NOT NULL AND expires_at > approved_at))
);

CREATE TABLE IF NOT EXISTS pix_lab_outbox (
    charge_id uuid NOT NULL REFERENCES pix_lab_charges(id),
    kind text NOT NULL CHECK (kind IN ('issue', 'notify')),
    state text NOT NULL CHECK (state IN ('pending', 'leased', 'uncertain', 'done', 'suppressed')),
    lease_id uuid,
    lease_until timestamptz,
    receipt text,
    PRIMARY KEY (charge_id, kind),
    CHECK ((state = 'leased' AND lease_id IS NOT NULL AND lease_until IS NOT NULL)
        OR (state <> 'leased' AND lease_id IS NULL AND lease_until IS NULL))
);

-- These two tables model the independent persistence boundary of the fake PSP.
CREATE TABLE IF NOT EXISTS pix_lab_psp_charges (
    txid varchar(32) PRIMARY KEY REFERENCES pix_lab_charges(txid),
    account text NOT NULL,
    amount numeric(12,2) NOT NULL CHECK (amount > 0)
);
CREATE TABLE IF NOT EXISTS pix_lab_psp_payments (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    txid varchar(32) NOT NULL REFERENCES pix_lab_psp_charges(txid),
    payment_ref varchar(64) NOT NULL,
    event jsonb NOT NULL,
    UNIQUE (txid, payment_ref)
);

CREATE TABLE IF NOT EXISTS pix_lab_inbox (
    event_id varchar(64) PRIMARY KEY,
    charge_id uuid NOT NULL REFERENCES pix_lab_charges(id),
    payload jsonb NOT NULL,
    outcome text NOT NULL DEFAULT 'received',
    received_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS pix_lab_inbox_pending ON pix_lab_inbox (received_at, event_id)
    WHERE outcome IN ('received', 'waiting_provider');

CREATE TABLE IF NOT EXISTS pix_lab_settlements (
    payment_ref varchar(64) PRIMARY KEY,
    charge_id uuid NOT NULL REFERENCES pix_lab_charges(id),
    amount numeric(12,2) NOT NULL CHECK (amount > 0),
    paid_at timestamptz NOT NULL,
    outcome text NOT NULL
);
CREATE INDEX IF NOT EXISTS pix_lab_settlements_charge ON pix_lab_settlements (charge_id);

-- CONNECT-INTEGRATION-03 — painel operacional: exceções tratadas por pessoa e
-- workers controlados. Idempotente (o install roda mais de uma vez).
ALTER TABLE pix_lab_charges DROP CONSTRAINT IF EXISTS pix_lab_charges_status_check;
ALTER TABLE pix_lab_charges ADD CONSTRAINT pix_lab_charges_status_check CHECK (status IN (
    'awaiting_approval', 'queued', 'active', 'uncertain', 'review', 'paid', 'expired', 'closed'
));

-- Uma decisão humana por divergência (liquidação ou evento); nunca editada.
CREATE TABLE IF NOT EXISTS pix_lab_resolutions (
    id uuid PRIMARY KEY,
    charge_id uuid NOT NULL REFERENCES pix_lab_charges(id),
    payment_ref varchar(64) UNIQUE REFERENCES pix_lab_settlements(payment_ref),
    event_id varchar(64) UNIQUE REFERENCES pix_lab_inbox(event_id),
    action text NOT NULL CHECK (action IN ('accept_late', 'refund_simulated', 'discard_event', 'reprocess')),
    reason_code text NOT NULL CHECK (reason_code ~ '^[a-z_]{3,40}$'),
    resolved_by varchar(64) NOT NULL,
    resolved_at timestamptz NOT NULL,
    CHECK (action = 'reprocess' OR num_nonnulls(payment_ref, event_id) = 1)
);
CREATE INDEX IF NOT EXISTS pix_lab_resolutions_charge ON pix_lab_resolutions (charge_id);

-- Interruptor e último resumo dos workers (linha única; só contagens).
CREATE TABLE IF NOT EXISTS pix_lab_worker_control (
    id smallint PRIMARY KEY CHECK (id = 1),
    paused boolean NOT NULL DEFAULT true,
    changed_by varchar(64),
    changed_at timestamptz,
    last_run_at timestamptz,
    last_run_by varchar(64),
    last_summary jsonb
);
INSERT INTO pix_lab_worker_control (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
