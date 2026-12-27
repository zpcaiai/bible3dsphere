-- The strict migration runner holds the transaction-scoped migration lock.
-- Existing users keep a NULL baseline to avoid a users-table rewrite. Only
-- AFTER installation can an approval have the baseline UUID. Unstamped
-- historical reviews remain visible for audit but confer no new authority.
SET LOCAL lock_timeout = '5s';

DO $preflight$
BEGIN
    IF (SELECT count(*) FROM pg_catalog.pg_trigger
        WHERE tgrelid = 'public.sunday_school_ai_formation_content_reviews'::regclass
          AND tgname IN ('btps_r1_review_assign_order','btps_r1_review_immutable_event')
          AND NOT tgisinternal AND tgenabled IN ('O','A')) <> 2 THEN
        RAISE EXCEPTION 'Review epochs require the immutable 0251 review ledger'
            USING ERRCODE = '55000';
    END IF;
END;
$preflight$;

ALTER TABLE public.users ADD COLUMN btps_reviewer_epoch uuid;
ALTER TABLE public.sunday_school_ai_formation_content_reviews
    ADD COLUMN reviewer_epoch uuid,
    ADD COLUMN reviewer_policy_revision uuid;

-- Explicit rotation is allowed but the replacement value always comes
-- from PostgreSQL. Recreated identities never inherit an old baseline.
CREATE FUNCTION public.btps_r1_user_epoch() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $user_epoch$
BEGIN
    IF TG_OP = 'INSERT'
       OR (NEW.id, NEW.email, NEW.is_admin, NEW.is_banned, NEW.btps_reviewer_epoch)
          IS DISTINCT FROM
          (OLD.id, OLD.email, OLD.is_admin, OLD.is_banned, OLD.btps_reviewer_epoch) THEN
        NEW.btps_reviewer_epoch := pg_catalog.gen_random_uuid();
    END IF;
    RETURN NEW;
END;
$user_epoch$;

CREATE TRIGGER btps_r1_rotate_user_epoch
    BEFORE INSERT OR UPDATE OF id, email, is_admin, is_banned, btps_reviewer_epoch
    ON public.users FOR EACH ROW EXECUTE FUNCTION public.btps_r1_user_epoch();

-- A role transfer, an ambiguous alias, or an account deletion transition
-- changes the effective identity. Invalidate both ends in the transaction
-- that made the change, even if another transaction restores access later.
CREATE FUNCTION public.btps_r1_invalidate_reviewer() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $invalidate$
DECLARE
    old_identity text;
    new_identity text;
    self_id bigint;
    old_id bigint;
    new_id bigint;
BEGIN
    IF TG_TABLE_NAME = 'account_deletion_requests' THEN
        IF TG_OP <> 'INSERT' AND OLD.status IN ('processing','completed') THEN
            old_id := OLD.user_id;
        END IF;
        IF TG_OP <> 'DELETE' AND NEW.status IN ('processing','completed') THEN
            new_id := NEW.user_id;
        END IF;
        IF old_id IS DISTINCT FROM new_id THEN
            UPDATE public.users SET btps_reviewer_epoch = pg_catalog.gen_random_uuid()
             WHERE id IN (old_id, new_id);
        END IF;
        RETURN NULL;
    END IF;

    IF TG_OP <> 'INSERT' THEN
        old_identity := pg_catalog.lower(OLD.email);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        new_identity := pg_catalog.lower(NEW.email);
    END IF;
    IF TG_TABLE_NAME = 'users' THEN
        -- Also retire other accounts whose case-insensitive identity became
        -- ambiguous. The epoch-only UPDATE cannot retrigger this alias hook.
        self_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END;
        IF old_identity IS NOT DISTINCT FROM new_identity THEN
            RETURN NULL;
        END IF;
    ELSIF TG_OP = 'UPDATE' AND old_identity IS NOT DISTINCT FROM new_identity
          AND OLD.role IS NOT DISTINCT FROM NEW.role THEN
        RETURN NULL;
    END IF;
    UPDATE public.users SET btps_reviewer_epoch = pg_catalog.gen_random_uuid()
     WHERE pg_catalog.lower(email) IN (old_identity, new_identity)
       AND id IS DISTINCT FROM self_id;
    RETURN NULL;
END;
$invalidate$;

CREATE TRIGGER btps_r1_alias_epoch
    AFTER INSERT OR DELETE OR UPDATE OF email ON public.users
    FOR EACH ROW EXECUTE FUNCTION public.btps_r1_invalidate_reviewer();
CREATE TRIGGER btps_r1_role_epoch
    AFTER INSERT OR DELETE OR UPDATE OF email, role ON public.user_roles
    FOR EACH ROW EXECUTE FUNCTION public.btps_r1_invalidate_reviewer();
CREATE TRIGGER btps_r1_deletion_epoch
    AFTER INSERT OR DELETE OR UPDATE OF user_id, status ON public.account_deletion_requests
    FOR EACH ROW EXECUTE FUNCTION public.btps_r1_invalidate_reviewer();

-- 0251 first locks the exact content version. Never wait on a competing
-- authority change while holding that parent. An exception rolls back
-- both the new event and its sequence. The API owns current role policy.
CREATE FUNCTION public.btps_r1_stamp_review_epoch() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $stamp$
DECLARE
    baseline CONSTANT uuid := '00000000-0000-0000-0000-000000000000';
    banned boolean;
BEGIN
    IF NEW.reviewer_epoch IS NOT NULL THEN
        RAISE EXCEPTION 'Reviewer epoch is assigned by PostgreSQL' USING ERRCODE = '23514';
    END IF;
    IF NEW.decision <> 'approve' THEN
        IF NEW.reviewer_policy_revision IS NOT NULL THEN
            RAISE EXCEPTION 'Only approvals bind a policy revision' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.reviewer_policy_revision IS NULL OR NEW.reviewer_policy_revision = baseline THEN
        RAISE EXCEPTION 'Reviewer policy revision required' USING ERRCODE = '23514';
    END IF;
    BEGIN
        SELECT coalesce(u.btps_reviewer_epoch, baseline), u.is_banned
          INTO STRICT NEW.reviewer_epoch, banned
          FROM public.users AS u
         WHERE pg_catalog.lower(u.email) = pg_catalog.lower(NEW.reviewer_email)
         ORDER BY u.email LIMIT 2 FOR SHARE NOWAIT;
    EXCEPTION WHEN no_data_found OR too_many_rows THEN
        RAISE EXCEPTION 'Missing or ambiguous reviewer identity' USING ERRCODE = '23514';
    END;
    IF banned IS DISTINCT FROM false THEN
        RAISE EXCEPTION 'Inactive reviewer identity' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$stamp$;

CREATE TRIGGER btps_r1_review_stamp_epoch
    BEFORE INSERT ON public.sunday_school_ai_formation_content_reviews
    FOR EACH ROW EXECUTE FUNCTION public.btps_r1_stamp_review_epoch();
