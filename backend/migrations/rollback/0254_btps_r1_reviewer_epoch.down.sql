-- Operator-only contract phase, excluded from forward migration discovery.
-- Run only while the service is quiesced, with the old policy configuration
-- still unavailable. Never discard the authorization history of a review.
-- elmos:allow-contract-phase
DO $rollback$
DECLARE
    prior_timeout text := pg_catalog.current_setting('lock_timeout');
    installed record;
    epoch_types jsonb;
BEGIN
    PERFORM pg_catalog.set_config('lock_timeout','5s',true);
    PERFORM pg_catalog.pg_advisory_xact_lock(27700419163927396::bigint);
    SELECT name,checksum INTO installed FROM public.schema_migrations
     WHERE version = '0254' FOR UPDATE;
    IF NOT FOUND OR installed.name IS DISTINCT FROM 'btps_r1_reviewer_epoch'
       OR installed.checksum IS DISTINCT FROM '169c39593febf11741306fa468dcd7da1e8e64815357d8132403b61bb0872874'
       OR EXISTS (SELECT FROM public.schema_migrations WHERE version > '0254') THEN
        RAISE EXCEPTION 'Rollback requires the exact 0254 ledger head' USING ERRCODE = '55000';
    END IF;
    LOCK TABLE public.users, public.sunday_school_ai_formation_content_reviews,
               public.user_roles, public.account_deletion_requests IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM public.sunday_school_ai_formation_content_reviews) THEN
        RAISE EXCEPTION 'Rollback would detach review history from its authorization'
            USING ERRCODE = '55000';
    END IF;
    SELECT pg_catalog.jsonb_object_agg(attname, pg_catalog.format_type(atttypid, atttypmod))
      INTO epoch_types FROM pg_catalog.pg_attribute
     WHERE NOT attisdropped AND NOT attnotnull AND NOT atthasdef AND (
           (attrelid = 'public.users'::regclass AND attname = 'btps_reviewer_epoch')
        OR (attrelid = 'public.sunday_school_ai_formation_content_reviews'::regclass
            AND attname IN ('reviewer_epoch','reviewer_policy_revision')));
    IF epoch_types IS DISTINCT FROM
        '{"btps_reviewer_epoch":"uuid","reviewer_epoch":"uuid","reviewer_policy_revision":"uuid"}'::jsonb THEN
        RAISE EXCEPTION 'Rollback refused for drifted epoch columns' USING ERRCODE = '55000';
    END IF;
    DROP TRIGGER btps_r1_review_stamp_epoch ON public.sunday_school_ai_formation_content_reviews;
    DROP TRIGGER btps_r1_deletion_epoch ON public.account_deletion_requests;
    DROP TRIGGER btps_r1_role_epoch ON public.user_roles;
    DROP TRIGGER btps_r1_alias_epoch ON public.users;
    DROP TRIGGER btps_r1_rotate_user_epoch ON public.users;
    DROP FUNCTION public.btps_r1_stamp_review_epoch();
    DROP FUNCTION public.btps_r1_invalidate_reviewer();
    DROP FUNCTION public.btps_r1_user_epoch();
    ALTER TABLE public.sunday_school_ai_formation_content_reviews
        DROP COLUMN reviewer_epoch, DROP COLUMN reviewer_policy_revision;
    ALTER TABLE public.users DROP COLUMN btps_reviewer_epoch;
    DELETE FROM public.schema_migrations WHERE version = '0254' AND checksum = installed.checksum;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Lost 0254 ledger lock' USING ERRCODE = '55000';
    END IF;
    PERFORM pg_catalog.set_config('lock_timeout',prior_timeout,true);
END;
$rollback$;
