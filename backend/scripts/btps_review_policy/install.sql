-- Operator-owned policy registry. Install once, in one transaction, after 0254.
-- The service account must not own this schema, the tables or their triggers.
-- Use a new revision on every change, including removal and reinstatement.
SET LOCAL lock_timeout = '5s';
DO $check$
BEGIN
    LOCK TABLE public.sunday_school_ai_formation_content_reviews IN SHARE ROW EXCLUSIVE MODE NOWAIT;
    IF NOT EXISTS (
        SELECT FROM pg_catalog.pg_trigger
         WHERE tgrelid = 'public.sunday_school_ai_formation_content_reviews'::regclass
           AND tgname = 'btps_r1_review_stamp_epoch' AND tgtype = 7 AND tgenabled IN ('O', 'A')
           AND tgfoid = 'public.btps_r1_stamp_review_epoch()'::regprocedure
           AND NOT tgisinternal
    ) THEN
        RAISE EXCEPTION 'Reviewer policy requires the 0254 epoch trigger' USING ERRCODE = '55000';
    END IF;
END;
$check$;

CREATE SCHEMA btps_authority;
REVOKE ALL ON SCHEMA btps_authority FROM PUBLIC;
CREATE TABLE btps_authority.reviewer_history (
    revision uuid PRIMARY KEY CHECK (revision <> '00000000-0000-0000-0000-000000000000'),
    reviewer_role text NOT NULL CHECK (reviewer_role IN (
        'theology_reviewer', 'pastoral_reviewer', 'child_safety_reviewer',
        'rights_reviewer', 'content_reviewer', 'accessibility_reviewer', 'release_reviewer'
    )),
    previous_revision uuid REFERENCES btps_authority.reviewer_history(revision),
    enabled boolean NOT NULL,
    change_reference text NOT NULL CHECK (change_reference ~ '^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$'),
    recorded_at timestamptz NOT NULL,
    recorded_by name NOT NULL,
    CHECK (previous_revision IS DISTINCT FROM revision),
    UNIQUE NULLS NOT DISTINCT (reviewer_role, previous_revision)
);
REVOKE ALL ON TABLE btps_authority.reviewer_history FROM PUBLIC;

-- A shared decision lock lasts through the caller's data read or publication.
-- The operator takes the exclusive counterpart. Neither side queues behind a
-- content/user lock. VOLATILE gives the query after lock acquisition a fresh
-- snapshot in READ COMMITTED, including when this is called by a trigger.
CREATE FUNCTION btps_authority.current_revisions()
RETURNS TABLE(role_name text, generation uuid)
LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path = pg_catalog AS $read$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Reviewer policy requires read committed' USING ERRCODE = '55000';
    END IF;
    IF NOT pg_try_advisory_xact_lock_shared(1112821843, 4) THEN
        RAISE EXCEPTION 'Reviewer policy is changing' USING ERRCODE = '55P03';
    END IF;
    RETURN QUERY
        SELECT h.reviewer_role, h.revision
          FROM btps_authority.reviewer_history AS h
         WHERE h.enabled AND NOT EXISTS (
             SELECT FROM btps_authority.reviewer_history AS n
              WHERE n.reviewer_role = h.reviewer_role AND n.previous_revision = h.revision
         );
END;
$read$;

CREATE FUNCTION btps_authority.record_rotation() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $rotate$
DECLARE
    head uuid;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Reviewer policy history is immutable' USING ERRCODE = '55000';
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Policy rotation requires read committed' USING ERRCODE = '55000';
    END IF;
    IF NOT pg_try_advisory_xact_lock(1112821843, 4) THEN
        RAISE EXCEPTION 'A policy decision or rotation is in progress' USING ERRCODE = '55P03';
    END IF;
    SELECT h.revision INTO head
      FROM btps_authority.reviewer_history AS h
     WHERE h.reviewer_role = NEW.reviewer_role AND NOT EXISTS (
         SELECT FROM btps_authority.reviewer_history AS n
          WHERE n.reviewer_role = h.reviewer_role AND n.previous_revision = h.revision
     );
    IF NEW.previous_revision IS DISTINCT FROM head THEN
        RAISE EXCEPTION 'Current reviewer policy changed' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (SELECT FROM public.sunday_school_ai_formation_content_reviews
               WHERE reviewer_policy_revision = NEW.revision) THEN
        RAISE EXCEPTION 'A revision already used by a review cannot be activated' USING ERRCODE = '23514';
    END IF;
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    RETURN NEW;
END;
$rotate$;

CREATE TRIGGER record_policy_rotation BEFORE INSERT ON btps_authority.reviewer_history
    FOR EACH ROW EXECUTE FUNCTION btps_authority.record_rotation();
CREATE TRIGGER preserve_policy_history BEFORE UPDATE OR DELETE OR TRUNCATE ON btps_authority.reviewer_history
    FOR EACH STATEMENT EXECUTE FUNCTION btps_authority.record_rotation();

CREATE FUNCTION btps_authority.require_current_vote() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $vote$
BEGIN
    IF NOT EXISTS (
        SELECT FROM btps_authority.current_revisions()
         WHERE role_name = NEW.reviewer_role AND generation = NEW.reviewer_policy_revision
    ) THEN
        RAISE EXCEPTION 'Inactive reviewer policy revision' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$vote$;

REVOKE ALL ON FUNCTION btps_authority.current_revisions(),
    btps_authority.record_rotation(), btps_authority.require_current_vote() FROM PUBLIC;
CREATE TRIGGER btps_r1_shared_revision
    BEFORE INSERT ON public.sunday_school_ai_formation_content_reviews
    FOR EACH ROW WHEN (NEW.decision = 'approve')
    EXECUTE FUNCTION btps_authority.require_current_vote();
