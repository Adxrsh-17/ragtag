-- Track A: Expense Claim Checker — PostgreSQL 16 + pgvector Schema

CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Versioned Policy & Rules
CREATE TABLE IF NOT EXISTS policy_versions (
    id          BIGSERIAL PRIMARY KEY,
    version     INT NOT NULL CHECK (version > 0),
    sha256      TEXT NOT NULL UNIQUE,
    is_active   BOOLEAN NOT NULL DEFAULT false,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_policy
    ON policy_versions (is_active) WHERE is_active;

CREATE TABLE IF NOT EXISTS policy_rules (
    id          BIGSERIAL PRIMARY KEY,
    version_id  BIGINT NOT NULL REFERENCES policy_versions(id) ON DELETE CASCADE,
    rule_id     TEXT NOT NULL,
    category    TEXT NOT NULL,
    title       TEXT NOT NULL,
    rule_text   TEXT NOT NULL,
    is_active   BOOLEAN NOT NULL DEFAULT false,
    embedding   vector(768),
    tsv         tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || rule_text)) STORED,
    UNIQUE (version_id, rule_id)
);

-- 2. Claims & Bills
CREATE TABLE IF NOT EXISTS claims (
    id           BIGSERIAL PRIMARY KEY,
    external_id  TEXT UNIQUE,
    employee_id  TEXT NOT NULL,
    grade        TEXT NOT NULL,
    trip_purpose TEXT NOT NULL,
    travel_start DATE NOT NULL,
    travel_end   DATE NOT NULL,
    manager_note TEXT,
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (travel_end >= travel_start)
);

CREATE TABLE IF NOT EXISTS bills (
    id            BIGSERIAL PRIMARY KEY,
    claim_id      BIGINT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    vendor        TEXT,
    bill_number   TEXT,
    bill_date     DATE,
    amount        NUMERIC(12,2) CHECK (amount >= 0),
    category      TEXT CHECK (category IN ('meal', 'cab', 'hotel', 'train', 'other')),
    gst_number    TEXT,
    bill_sha256   TEXT NOT NULL,
    vendor_norm   TEXT GENERATED ALWAYS AS (
        lower(regexp_replace(trim(coalesce(vendor, '')), '\s+', ' ', 'g'))
    ) STORED,
    bill_number_norm TEXT GENERATED ALWAYS AS (
        lower(regexp_replace(coalesce(bill_number, ''), '[^a-zA-Z0-9]', '', 'g'))
    ) STORED,
    raw_extracted JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Duplicate bill enforcement (partial unique index when key fields are present)
CREATE UNIQUE INDEX IF NOT EXISTS idx_bills_no_duplicate
    ON bills (vendor, bill_number, bill_date, amount)
    WHERE vendor IS NOT NULL AND bill_number IS NOT NULL AND bill_date IS NOT NULL AND amount IS NOT NULL;

-- 3. Decisions & Audit Logs (written together in 1 ACID transaction)
CREATE TABLE IF NOT EXISTS decisions (
    id            BIGSERIAL PRIMARY KEY,
    claim_id      BIGINT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    decision      TEXT NOT NULL CHECK (decision IN ('approve', 'reject', 'needs_more_info')),
    rule_id       TEXT NOT NULL,
    reason        TEXT NOT NULL,
    model_version TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id              BIGSERIAL PRIMARY KEY,
    decision_id     BIGINT NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    sql_flags       JSONB NOT NULL DEFAULT '{}'::jsonb,
    retrieved_rules TEXT[] NOT NULL DEFAULT '{}',
    raw_llm_output  JSONB NOT NULL DEFAULT '{}'::jsonb,
    latency_ms      INT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 4. 50,000-Row History Table (for EXPLAIN ANALYZE indexing & partitioning proof)
CREATE TABLE IF NOT EXISTS claims_history (
    id          BIGSERIAL PRIMARY KEY,
    employee_id TEXT NOT NULL,
    bill_date   DATE NOT NULL,
    vendor      TEXT NOT NULL,
    bill_number TEXT NOT NULL,
    amount      NUMERIC(12,2) NOT NULL CHECK (amount >= 0),
    category    TEXT NOT NULL
);
