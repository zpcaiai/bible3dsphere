-- Purpose-bound, opt-in preferences. No chat transcripts, audio or model answers.
CREATE TABLE IF NOT EXISTS jdt_memory_consent (
    owner_email TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_email, tenant_id)
);
CREATE TABLE IF NOT EXISTS jdt_memory_items (
    id UUID PRIMARY KEY,
    owner_email TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('preferred_name','language','reply_style','learning_goal','interests')),
    value VARCHAR(240) NOT NULL CHECK (length(trim(value)) > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    UNIQUE (owner_email, tenant_id, kind),
    FOREIGN KEY (owner_email, tenant_id) REFERENCES jdt_memory_consent(owner_email, tenant_id) ON DELETE CASCADE,
    CHECK (expires_at > created_at AND expires_at <= created_at + interval '30 days')
);
CREATE INDEX IF NOT EXISTS jdt_memory_expiry ON jdt_memory_items(expires_at);
CREATE TABLE IF NOT EXISTS jdt_tool_audit (
    id UUID PRIMARY KEY,
    owner_email TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    tool_name VARCHAR(40) NOT NULL,
    input_sha256 CHAR(64) NOT NULL CHECK (input_sha256 ~ '^[0-9a-f]{64}$'),
    state TEXT NOT NULL CHECK (state IN ('STARTED','SUCCEEDED','FAILED','DENIED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jdt_audit_owner_time ON jdt_tool_audit(owner_email, tenant_id, created_at);
CREATE TABLE IF NOT EXISTS jdt_playback_receipts (
    id UUID PRIMARY KEY,
    token_sha256 CHAR(64) NOT NULL UNIQUE,
    owner_email TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    answer_sha256 CHAR(64) NOT NULL,
    voice_sha256 CHAR(64) NOT NULL,
    review_state TEXT NOT NULL CHECK (review_state IN ('OWNER_REVIEW_ALLOWED','INDEPENDENT_REVIEW_REQUIRED')),
    state TEXT NOT NULL DEFAULT 'ISSUED' CHECK (state IN ('ISSUED','RENDERING','CONSUMED','FAILED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL DEFAULT now() + interval '5 minutes',
    CHECK (expires_at > created_at AND expires_at <= created_at + interval '10 minutes')
);
CREATE INDEX IF NOT EXISTS jdt_playback_expiry ON jdt_playback_receipts(expires_at);

-- Reuse the application's dynamic personal_email_tables()/erase_user_data walker.
-- Generated aliases cannot diverge from the trusted owner identity.
ALTER TABLE jdt_memory_consent ADD COLUMN email TEXT GENERATED ALWAYS AS (lower(owner_email)) STORED;
ALTER TABLE jdt_memory_items ADD COLUMN email TEXT GENERATED ALWAYS AS (lower(owner_email)) STORED;
ALTER TABLE jdt_tool_audit ADD COLUMN email TEXT GENERATED ALWAYS AS (lower(owner_email)) STORED;
ALTER TABLE jdt_playback_receipts ADD COLUMN email TEXT GENERATED ALWAYS AS (lower(owner_email)) STORED;

ALTER TABLE jdt_memory_consent ENABLE ROW LEVEL SECURITY;
ALTER TABLE jdt_memory_consent FORCE ROW LEVEL SECURITY;
CREATE POLICY jdt_memory_consent_owner ON jdt_memory_consent
 USING (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true))
 WITH CHECK (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true));
ALTER TABLE jdt_memory_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE jdt_memory_items FORCE ROW LEVEL SECURITY;
CREATE POLICY jdt_memory_items_owner ON jdt_memory_items
 USING (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true))
 WITH CHECK (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true));
ALTER TABLE jdt_tool_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE jdt_tool_audit FORCE ROW LEVEL SECURITY;
CREATE POLICY jdt_tool_audit_owner ON jdt_tool_audit
 USING (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true))
 WITH CHECK (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true));
ALTER TABLE jdt_playback_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE jdt_playback_receipts FORCE ROW LEVEL SECURITY;
CREATE POLICY jdt_playback_receipts_owner ON jdt_playback_receipts
 USING (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true))
 WITH CHECK (owner_email = current_setting('app.jdt_owner', true) AND tenant_id = current_setting('app.jdt_tenant', true));
