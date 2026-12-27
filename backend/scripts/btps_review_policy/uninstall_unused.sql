-- Operator-only cancellation of an UNUSED installation in one transaction.
-- Once activated, retain all history, suspend access and rotate forward.
-- elmos:allow-contract-phase
DO $unused$
DECLARE
    columns_seen jsonb;
    prior_timeout text := pg_catalog.current_setting('lock_timeout');
BEGIN
    PERFORM pg_catalog.set_config('lock_timeout', '5s', true);
    IF NOT pg_catalog.pg_try_advisory_xact_lock(1112821843, 4) THEN
        RAISE EXCEPTION 'A policy decision or rotation is in progress' USING ERRCODE = '55P03';
    END IF;
    LOCK TABLE public.sunday_school_ai_formation_content_reviews,
               btps_authority.reviewer_history IN ACCESS EXCLUSIVE MODE NOWAIT;
    SELECT pg_catalog.jsonb_object_agg(attname, pg_catalog.format_type(atttypid, atttypmod))
      INTO columns_seen FROM pg_catalog.pg_attribute
     WHERE attrelid = 'btps_authority.reviewer_history'::regclass
       AND attnum > 0 AND NOT attisdropped;
    IF columns_seen IS DISTINCT FROM '{
        "revision":"uuid", "reviewer_role":"text", "previous_revision":"uuid",
        "enabled":"boolean", "change_reference":"text",
        "recorded_at":"timestamp with time zone", "recorded_by":"name"
    }'::jsonb
       OR EXISTS (SELECT FROM btps_authority.reviewer_history)
       OR (SELECT count(*) FROM pg_catalog.pg_trigger
            WHERE tgrelid = 'btps_authority.reviewer_history'::regclass
              AND NOT tgisinternal) <> 2
       OR (SELECT count(*) FROM pg_catalog.pg_trigger
            WHERE tgrelid = 'btps_authority.reviewer_history'::regclass
              AND tgfoid = 'btps_authority.record_rotation()'::regprocedure
              AND tgenabled IN ('O', 'A') AND NOT tgisinternal
              AND ((tgname = 'record_policy_rotation' AND tgtype = 7)
                   OR (tgname = 'preserve_policy_history' AND tgtype = 58))) <> 2
       OR NOT EXISTS (
           SELECT FROM pg_catalog.pg_trigger
            WHERE tgrelid = 'public.sunday_school_ai_formation_content_reviews'::regclass
              AND tgname = 'btps_r1_shared_revision' AND tgtype = 7
              AND tgfoid = 'btps_authority.require_current_vote()'::regprocedure
              AND tgenabled IN ('O', 'A') AND NOT tgisinternal
       ) THEN
        RAISE EXCEPTION 'Cannot detach an active or drifted policy registry' USING ERRCODE = '55000';
    END IF;
    DROP TRIGGER btps_r1_shared_revision ON public.sunday_school_ai_formation_content_reviews;
    DROP FUNCTION btps_authority.require_current_vote();
    DROP TRIGGER record_policy_rotation ON btps_authority.reviewer_history;
    DROP TRIGGER preserve_policy_history ON btps_authority.reviewer_history;
    DROP FUNCTION btps_authority.record_rotation();
    DROP FUNCTION btps_authority.current_revisions();
    DROP TABLE btps_authority.reviewer_history;
    DROP SCHEMA btps_authority RESTRICT;
    PERFORM pg_catalog.set_config('lock_timeout', prior_timeout, true);
END;
$unused$;
