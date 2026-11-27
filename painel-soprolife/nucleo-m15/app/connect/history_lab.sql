-- Instalado explicitamente em um banco descartável migrado, nunca no Alembic.
CREATE TABLE IF NOT EXISTS connect_lab_session (
    tenant text, number text, refused boolean NOT NULL DEFAULT false,
    deadline timestamptz NOT NULL, PRIMARY KEY (tenant, number)
);
ALTER TABLE connect_lab_history ADD COLUMN IF NOT EXISTS echo_ref text;
ALTER TABLE connect_lab_history ADD COLUMN IF NOT EXISTS phone_ref text;
ALTER TABLE connect_lab_history ADD COLUMN IF NOT EXISTS failed boolean NOT NULL DEFAULT false;

CREATE OR REPLACE FUNCTION connect_lab_reconcile() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.channel <> 'whatsapp' THEN RETURN NEW; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.tenant || ':' || NEW.account_id, 0));
    IF TG_TABLE_NAME = 'connect_event_receipts' THEN
        IF NEW.kind IN ('message','echo') THEN
            DELETE FROM connect_lab_history WHERE tenant=NEW.tenant AND number=NEW.account_id
                AND kind='message' AND NEW.event_key IN (ref,echo_ref);
        END IF;
    ELSE
        DELETE FROM connect_lab_history WHERE tenant=NEW.tenant AND number=NEW.account_id
            AND (kind='queue' OR NEW.sender_ref IN (contact_ref,phone_ref));
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER connect_lab_receipt AFTER INSERT ON connect_event_receipts
    FOR EACH ROW EXECUTE FUNCTION connect_lab_reconcile();
CREATE OR REPLACE TRIGGER connect_lab_erasure AFTER INSERT OR UPDATE ON connect_erasures
    FOR EACH ROW EXECUTE FUNCTION connect_lab_reconcile();
CREATE OR REPLACE TRIGGER connect_lab_suppression AFTER INSERT ON connect_suppressions
    FOR EACH ROW EXECUTE FUNCTION connect_lab_reconcile();
ALTER TABLE connect_lab_history ADD COLUMN IF NOT EXISTS provider_digest bytea;
CREATE OR REPLACE FUNCTION connect_lab_provider() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE num text;
BEGIN
    IF NEW.provider_ref IS NULL THEN RETURN NEW; END IF;
    SELECT account_id INTO num FROM connect_conversations WHERE tenant=NEW.tenant
        AND id=NEW.conversation_id AND channel='whatsapp';
    IF num IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(hashtextextended(NEW.tenant || ':' || num, 0));
        DELETE FROM connect_lab_history WHERE tenant=NEW.tenant AND number=num AND kind='message'
            AND provider_digest=sha256(convert_to(NEW.tenant || ':' || num || ':' || NEW.provider_ref,'UTF8'));
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER connect_lab_provider_message AFTER INSERT OR UPDATE OF provider_ref ON connect_messages
    FOR EACH ROW EXECUTE FUNCTION connect_lab_provider();
CREATE OR REPLACE TRIGGER connect_lab_provider_delivery AFTER INSERT OR UPDATE OF provider_ref ON connect_outbox
    FOR EACH ROW EXECUTE FUNCTION connect_lab_provider();
