-- A
CREATE TABLE IF NOT EXISTS integration_nonce(
 caller TEXT NOT NULL, nonce TEXT NOT NULL, expires_ms BIGINT NOT NULL,
 PRIMARY KEY(caller,nonce));
CREATE TABLE IF NOT EXISTS integration_preference(
 user_key TEXT PRIMARY KEY NOT NULL, auto_expand INTEGER NOT NULL DEFAULT 0 CHECK(auto_expand IN (0,1)));
CREATE TABLE IF NOT EXISTS integration_nav(
 nav_id TEXT PRIMARY KEY NOT NULL, user_key TEXT NOT NULL, request_id TEXT NOT NULL,
 identity_json TEXT NOT NULL,
 input_hash TEXT NOT NULL, path TEXT NOT NULL, parent_id TEXT, target_key TEXT NOT NULL,
 create_json TEXT, issued_ms BIGINT NOT NULL, expires_ms BIGINT NOT NULL,
 UNIQUE(user_key,request_id));
CREATE TABLE IF NOT EXISTS integration_handoff(
 ticket_hash TEXT PRIMARY KEY NOT NULL, source_app TEXT NOT NULL, request_id TEXT NOT NULL,
 body_hash TEXT NOT NULL, user_key TEXT NOT NULL, nav_id TEXT NOT NULL UNIQUE,
 payload_json TEXT, issued_ms BIGINT NOT NULL, expires_ms BIGINT NOT NULL,
 proof_hash TEXT, epoch_hash TEXT, proof_expires_ms BIGINT,
 consume_hash TEXT, identity_json TEXT NOT NULL,
 consumed_ms BIGINT, consume_id TEXT, result_json TEXT, return_path TEXT,
 nav_expires_ms BIGINT NOT NULL, UNIQUE(source_app,request_id),
 CHECK(expires_ms=issued_ms+300000),
 CHECK((proof_hash IS NULL AND epoch_hash IS NULL AND proof_expires_ms IS NULL)
    OR (proof_hash IS NOT NULL AND epoch_hash IS NOT NULL AND proof_expires_ms IS NOT NULL
      AND length(proof_hash)=64 AND length(epoch_hash)=64 AND proof_expires_ms=issued_ms+120000
      AND consumed_ms IS NULL)),
 CHECK((consumed_ms IS NULL AND consume_id IS NULL AND consume_hash IS NULL AND result_json IS NULL)
    OR (consumed_ms IS NOT NULL AND consume_id IS NOT NULL AND consume_id=nav_id
      AND consume_hash IS NOT NULL AND payload_json IS NULL)));
CREATE TABLE IF NOT EXISTS integration_flow(
 resume_hash TEXT PRIMARY KEY NOT NULL, browser_hash TEXT NOT NULL, state_hash TEXT UNIQUE,
 target_hash TEXT NOT NULL,
 flow_json TEXT NOT NULL, silent_used INTEGER NOT NULL DEFAULT 0 CHECK(silent_used IN (0,1)),
 interactive_used INTEGER NOT NULL DEFAULT 0 CHECK(interactive_used IN (0,1)),
 expires_ms BIGINT NOT NULL, used_ms BIGINT, UNIQUE(browser_hash,target_hash));
CREATE INDEX IF NOT EXISTS idx_flow_expiry ON integration_flow(expires_ms);
CREATE INDEX IF NOT EXISTS idx_ticket_expiry ON integration_handoff(expires_ms);
-- Pending due_ms is the publication deadline. Terminal due_ms is the earliest
-- deletion time, after the entire refresh lifetime. Missing rows never authorize.
CREATE TABLE IF NOT EXISTS integration_family_cleanup(
 family_id TEXT PRIMARY KEY NOT NULL, user_id INTEGER NOT NULL,
 access_jti TEXT NOT NULL, store_scope TEXT NOT NULL, due_ms BIGINT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','confirmed','revoked')));
CREATE INDEX IF NOT EXISTS idx_family_cleanup_due ON integration_family_cleanup(store_scope,due_ms);
-- A2
CREATE TABLE IF NOT EXISTS integration_oidc_binding(
 school_id TEXT NOT NULL, issuer TEXT NOT NULL, subject TEXT NOT NULL,
 local_user_id INTEGER NOT NULL REFERENCES users(id),
 PRIMARY KEY(school_id,issuer,subject), UNIQUE(school_id,issuer,local_user_id));
-- D
CREATE TABLE IF NOT EXISTS integration_context(
 conversation_id INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
 user_key TEXT NOT NULL, source_app TEXT NOT NULL, resource_key TEXT NOT NULL,
 public_json TEXT NOT NULL, private_json TEXT, check_json TEXT NOT NULL,
 nav_id TEXT NOT NULL, updated_ms BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_context_owner ON integration_context(user_key,source_app,resource_key);
CREATE TABLE IF NOT EXISTS integration_image(
 conversation_id INTEGER NOT NULL REFERENCES integration_context(conversation_id) ON DELETE CASCADE,
 asset_id TEXT NOT NULL, mime TEXT NOT NULL, sha256 TEXT NOT NULL, data BLOB NOT NULL,
 PRIMARY KEY(conversation_id,asset_id));
CREATE TABLE IF NOT EXISTS integration_cursor(
 school_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('questions','animations')),
 seq BIGINT NOT NULL DEFAULT 0, PRIMARY KEY(school_id,kind));
CREATE TABLE IF NOT EXISTS integration_hint(
 hint_id TEXT PRIMARY KEY NOT NULL, user_key TEXT NOT NULL, conversation_id INTEGER NOT NULL,
 message_id INTEGER, ref_json TEXT NOT NULL, generated_ms BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS integration_clock(
 sample_id TEXT PRIMARY KEY NOT NULL, user_key TEXT NOT NULL, server_ms BIGINT NOT NULL);
-- E
CREATE TABLE IF NOT EXISTS integration_shown(
 event_id TEXT PRIMARY KEY NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 user_key TEXT NOT NULL, hint_id TEXT NOT NULL, question_id TEXT NOT NULL,
 version TEXT NOT NULL, child_key TEXT NOT NULL, day TEXT, receipt_json TEXT NOT NULL,
 evidence_json TEXT, received_ms BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_shown_lookup ON integration_shown
 (user_key,question_id,version,child_key,day,hint_id);
-- E 仅 SA
CREATE TABLE IF NOT EXISTS integration_outbox(
 event_id TEXT PRIMARY KEY NOT NULL REFERENCES integration_shown(event_id),
 revision INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 next_ms BIGINT NOT NULL, sent_ms BIGINT, last_error TEXT);
CREATE INDEX IF NOT EXISTS idx_outbox_due ON integration_outbox(sent_ms,next_ms);
