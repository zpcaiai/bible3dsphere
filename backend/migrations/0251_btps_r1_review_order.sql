-- Transactional per-content/version acceptance order. Historical reviews keep
-- NULL: UUIDs and transaction-start timestamps cannot reconstruct chronology.
-- Reapplication validates the complete owned installation and preserves data;
-- partial installations and incompatible catalog shapes fail closed.
DO $migration$
DECLARE
    parent_oid oid := 'public.sunday_school_ai_formation_content'::regclass;
    reviews_oid oid := 'public.sunday_school_ai_formation_content_reviews'::regclass;
    counter_att smallint;
    sequence_att smallint;
    content_id_att smallint;
    version_att smallint;
    content_id_collation oid;
    version_collation oid;
    installation_exists boolean;
    expected_name text;
    expected_body text;
    assign_source CONSTANT text := $assign$
BEGIN
    IF NEW.event_seq IS NOT NULL THEN
        RAISE EXCEPTION 'Review acceptance order must be assigned by the database'
            USING ERRCODE = '23514';
    END IF;
    -- Exact parent row locking serializes acceptance. The increment and review
    -- share one transaction, including any later audit failure or rollback.
    UPDATE public.sunday_school_ai_formation_content
       SET review_event_seq_counter = review_event_seq_counter + 1
     WHERE id = NEW.content_id
       AND version = NEW.content_version
       AND content_sha256 = NEW.content_sha256
     RETURNING review_event_seq_counter INTO NEW.event_seq;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Review must bind an existing exact content version and hash'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$assign$;
    counter_source CONSTANT text := $counter$
BEGIN
    IF NEW.review_event_seq_counter < OLD.review_event_seq_counter THEN
        RAISE EXCEPTION 'Review acceptance counter cannot decrease'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$counter$;
    immutable_source CONSTANT text := $immutable$
DECLARE
    identity_redacted public.sunday_school_ai_formation_content_reviews%ROWTYPE;
BEGIN
    IF NEW IS NOT DISTINCT FROM OLD THEN
        RETURN NEW;
    END IF;
    -- Canonical erase_user_data owns permission and account-erasure workflow.
    -- This compatibility exception permits only terminal identity redaction;
    -- it supplies no authentication, privilege, or general identity editing.
    IF NEW.reviewer_email = '[erased]' AND OLD.reviewer_email IS DISTINCT FROM '[erased]' THEN
        identity_redacted := NEW;
        identity_redacted.reviewer_email := OLD.reviewer_email;
        IF identity_redacted IS NOT DISTINCT FROM OLD THEN
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION 'Accepted review event fields cannot be rewritten'
        USING ERRCODE = '23514';
END;
$immutable$;
BEGIN
    SELECT attnum INTO counter_att FROM pg_catalog.pg_attribute
        WHERE attrelid=parent_oid AND attname='review_event_seq_counter' AND NOT attisdropped;
    SELECT attnum INTO sequence_att FROM pg_catalog.pg_attribute
        WHERE attrelid=reviews_oid AND attname='event_seq' AND NOT attisdropped;
    SELECT attnum, attcollation INTO content_id_att, content_id_collation
        FROM pg_catalog.pg_attribute
        WHERE attrelid=reviews_oid AND attname='content_id' AND NOT attisdropped;
    SELECT attnum, attcollation INTO version_att, version_collation
        FROM pg_catalog.pg_attribute
        WHERE attrelid=reviews_oid AND attname='content_version' AND NOT attisdropped;

    installation_exists := counter_att IS NOT NULL OR sequence_att IS NOT NULL
        OR pg_catalog.to_regclass('public.idx_ai_formation_review_event_seq') IS NOT NULL
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_proc
            WHERE pronamespace='public'::regnamespace AND proname IN
                ('btps_r1_review_assign_order','btps_r1_review_counter_no_decrease','btps_r1_review_immutable_event'))
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_trigger
            WHERE tgrelid IN (parent_oid,reviews_oid) AND tgname IN
                ('btps_r1_review_assign_order','btps_r1_review_counter_no_decrease','btps_r1_review_immutable_event'))
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_constraint
            WHERE conrelid IN (parent_oid,reviews_oid) AND conname IN
                ('ai_formation_review_counter_nonnegative','ai_formation_review_event_seq_positive'));

    IF installation_exists THEN
        IF NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
            WHERE a.attrelid=parent_oid AND a.attnum=counter_att
                AND a.atttypid='pg_catalog.int8'::regtype AND a.atttypmod=-1
                AND a.attnotnull AND NOT a.attisdropped
                AND a.attidentity='' AND a.attgenerated=''
                AND pg_catalog.pg_get_expr(d.adbin,d.adrelid) IN ('0','0::bigint','(0)::bigint','''0''::bigint')
        ) OR NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_attribute a
            WHERE a.attrelid=reviews_oid AND a.attnum=sequence_att
                AND a.atttypid='pg_catalog.int8'::regtype AND a.atttypmod=-1
                AND NOT a.attnotnull AND NOT a.attisdropped
                AND NOT a.atthasdef AND a.attidentity='' AND a.attgenerated=''
        ) THEN
            RAISE EXCEPTION 'Incomplete or incompatible review-order column installation'
                USING ERRCODE='23514';
        END IF;

        -- Strip only deparser parentheses/spaces. The remaining tokens must be
        -- the exact two owned scalar checks, with no extra expression accepted.
        IF NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_constraint
            WHERE conrelid=parent_oid AND conname='ai_formation_review_counter_nonnegative'
                AND contype='c' AND convalidated AND NOT connoinherit
                AND NOT condeferrable AND NOT condeferred
                AND conkey=ARRAY[counter_att]::smallint[]
                AND pg_catalog.translate(pg_catalog.pg_get_expr(conbin,conrelid),' ()','')='review_event_seq_counter>=0'
        ) OR NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_constraint
            WHERE conrelid=reviews_oid AND conname='ai_formation_review_event_seq_positive'
                AND contype='c' AND convalidated AND NOT connoinherit
                AND NOT condeferrable AND NOT condeferred
                AND conkey=ARRAY[sequence_att]::smallint[]
                AND pg_catalog.translate(pg_catalog.pg_get_expr(conbin,conrelid),' ()','')='event_seqISNULLORevent_seq>0'
        ) THEN
            RAISE EXCEPTION 'Incomplete or incompatible review-order check installation'
                USING ERRCODE='23514';
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_index i
            JOIN pg_catalog.pg_class c ON c.oid=i.indexrelid
            JOIN pg_catalog.pg_am am ON am.oid=c.relam
            JOIN pg_catalog.pg_opclass text_ops ON text_ops.opcname='text_ops'
                AND text_ops.opcnamespace='pg_catalog'::regnamespace AND text_ops.opcmethod=am.oid
            JOIN pg_catalog.pg_opclass int_ops ON int_ops.opcname='int8_ops'
                AND int_ops.opcnamespace='pg_catalog'::regnamespace AND int_ops.opcmethod=am.oid
            WHERE c.oid=pg_catalog.to_regclass('public.idx_ai_formation_review_event_seq')
                AND c.relkind='i' AND am.amname='btree' AND i.indrelid=reviews_oid
                AND i.indisunique AND i.indisvalid AND i.indisready AND i.indislive AND i.indimmediate
                AND NOT i.indisprimary AND NOT i.indisexclusion AND NOT i.indnullsnotdistinct
                AND i.indnkeyatts=3 AND i.indnatts=3 AND i.indpred IS NULL AND i.indexprs IS NULL
                AND i.indkey::text=pg_catalog.format('%s %s %s',content_id_att,version_att,sequence_att)
                AND i.indclass[0]=text_ops.oid AND i.indclass[1]=text_ops.oid AND i.indclass[2]=int_ops.oid
                AND i.indcollation[0]=content_id_collation AND i.indcollation[1]=version_collation AND i.indcollation[2]=0
                AND i.indoption[0]=0 AND i.indoption[1]=0 AND i.indoption[2]=0
        ) THEN
            RAISE EXCEPTION 'Incomplete or incompatible review-order index installation'
                USING ERRCODE='23514';
        END IF;

        IF (SELECT count(*) FROM pg_catalog.pg_proc
            WHERE pronamespace='public'::regnamespace AND proname IN
                ('btps_r1_review_assign_order','btps_r1_review_counter_no_decrease','btps_r1_review_immutable_event')) <> 3 THEN
            RAISE EXCEPTION 'Incomplete or overloaded review-order function installation'
                USING ERRCODE='23514';
        END IF;
        FOR expected_name, expected_body IN SELECT * FROM (VALUES
            ('btps_r1_review_assign_order',assign_source),
            ('btps_r1_review_counter_no_decrease',counter_source),
            ('btps_r1_review_immutable_event',immutable_source)
        ) AS expected(name,body) LOOP
            IF NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_proc p
                JOIN pg_catalog.pg_language l ON l.oid=p.prolang
                WHERE p.pronamespace='public'::regnamespace AND p.proname=expected_name
                    AND p.pronargs=0 AND p.pronargdefaults=0 AND p.prokind='f'
                    AND p.prorettype='pg_catalog.trigger'::regtype AND l.lanname='plpgsql'
                    AND NOT p.prosecdef AND NOT p.proisstrict AND NOT p.proretset AND NOT p.proleakproof
                    AND p.provolatile='v' AND p.proparallel='u' AND p.prosupport=0
                    AND p.proconfig=ARRAY['search_path=pg_catalog']::text[] AND p.prosrc=expected_body
            ) THEN
                RAISE EXCEPTION 'Incomplete or incompatible review-order function: %',expected_name
                    USING ERRCODE='23514';
            END IF;
        END LOOP;

        IF (SELECT count(*) FROM pg_catalog.pg_trigger
            WHERE tgrelid IN (parent_oid,reviews_oid) AND tgname IN
                ('btps_r1_review_assign_order','btps_r1_review_counter_no_decrease','btps_r1_review_immutable_event')) <> 3
        OR NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_trigger
            WHERE tgrelid=reviews_oid AND tgname='btps_r1_review_assign_order' AND tgtype=7
                AND tgfoid=pg_catalog.to_regprocedure('public.btps_r1_review_assign_order()')
                AND tgattr::text='' AND tgenabled='O' AND NOT tgisinternal
                AND tgnargs=0 AND pg_catalog.octet_length(tgargs)=0 AND tgqual IS NULL
                AND tgconstraint=0 AND NOT tgdeferrable AND NOT tginitdeferred
                AND tgoldtable IS NULL AND tgnewtable IS NULL AND tgparentid=0
        ) OR NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_trigger
            WHERE tgrelid=reviews_oid AND tgname='btps_r1_review_immutable_event' AND tgtype=19
                AND tgfoid=pg_catalog.to_regprocedure('public.btps_r1_review_immutable_event()')
                AND tgattr::text='' AND tgenabled='O' AND NOT tgisinternal
                AND tgnargs=0 AND pg_catalog.octet_length(tgargs)=0 AND tgqual IS NULL
                AND tgconstraint=0 AND NOT tgdeferrable AND NOT tginitdeferred
                AND tgoldtable IS NULL AND tgnewtable IS NULL AND tgparentid=0
        ) OR NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_trigger
            WHERE tgrelid=parent_oid AND tgname='btps_r1_review_counter_no_decrease' AND tgtype=19
                AND tgfoid=pg_catalog.to_regprocedure('public.btps_r1_review_counter_no_decrease()')
                AND tgattr::text=counter_att::text AND tgenabled='O' AND NOT tgisinternal
                AND tgnargs=0 AND pg_catalog.octet_length(tgargs)=0 AND tgqual IS NULL
                AND tgconstraint=0 AND NOT tgdeferrable AND NOT tginitdeferred
                AND tgoldtable IS NULL AND tgnewtable IS NULL AND tgparentid=0
        ) THEN
            RAISE EXCEPTION 'Incomplete or incompatible review-order trigger installation'
                USING ERRCODE='23514';
        END IF;
        RETURN;
    END IF;

    ALTER TABLE public.sunday_school_ai_formation_content
        ADD COLUMN review_event_seq_counter BIGINT NOT NULL DEFAULT 0
        CONSTRAINT ai_formation_review_counter_nonnegative CHECK (review_event_seq_counter >= 0);
    ALTER TABLE public.sunday_school_ai_formation_content_reviews
        ADD COLUMN event_seq BIGINT
        CONSTRAINT ai_formation_review_event_seq_positive CHECK (event_seq IS NULL OR event_seq > 0);
    CREATE UNIQUE INDEX idx_ai_formation_review_event_seq
        ON public.sunday_school_ai_formation_content_reviews (content_id,content_version,event_seq);

    FOR expected_name, expected_body IN SELECT * FROM (VALUES
        ('btps_r1_review_assign_order',assign_source),
        ('btps_r1_review_counter_no_decrease',counter_source),
        ('btps_r1_review_immutable_event',immutable_source)
    ) AS expected(name,body) LOOP
        EXECUTE pg_catalog.format(
            'CREATE FUNCTION public.%I() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS %L',
            expected_name,expected_body);
    END LOOP;
    CREATE TRIGGER btps_r1_review_assign_order
        BEFORE INSERT ON public.sunday_school_ai_formation_content_reviews
        FOR EACH ROW EXECUTE FUNCTION public.btps_r1_review_assign_order();
    CREATE TRIGGER btps_r1_review_immutable_event
        BEFORE UPDATE ON public.sunday_school_ai_formation_content_reviews
        FOR EACH ROW EXECUTE FUNCTION public.btps_r1_review_immutable_event();
    CREATE TRIGGER btps_r1_review_counter_no_decrease
        BEFORE UPDATE OF review_event_seq_counter ON public.sunday_school_ai_formation_content
        FOR EACH ROW EXECUTE FUNCTION public.btps_r1_review_counter_no_decrease();

    COMMENT ON COLUMN public.sunday_school_ai_formation_content.review_event_seq_counter IS
        'Transactional per-content/version acceptance counter; monotone, may contain gaps, never inferred historical chronology or an accepted-row count.';
    COMMENT ON COLUMN public.sunday_school_ai_formation_content_reviews.event_seq IS
        'Database-assigned per-content/version acceptance order; NULL means legacy chronology is unknown. Local schema evidence does not establish approval, publication, or independent governance acceptance.';
END;
$migration$;
