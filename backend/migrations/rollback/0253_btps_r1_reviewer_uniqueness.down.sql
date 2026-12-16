-- Operator-only candidate. The application scanner excludes rollback/.
-- Require the exact0253 source checksum and exact index catalog before removal.
-- Only this index and its own migration ledger row are removed; data is retained.
DO $rollback$
DECLARE
    caller_search_path CONSTANT text := pg_catalog.current_setting('search_path');
    caller_lock_timeout CONSTANT text := pg_catalog.current_setting('lock_timeout');
    index_oid oid;
    actual_identity jsonb;
    expected_definition CONSTANT text := $definition$CREATE UNIQUE INDEX uq_btps_wo_asset_version_reviewer ON public.sunday_school_ai_formation_review_work_orders USING btree (asset_kind, asset_id, content_version, lower(btrim(assigned_reviewer))) WHERE ((assigned_reviewer IS NOT NULL) AND (assigned_reviewer <> '[erased]'::text))$definition$;
    applied_name text;
    applied_checksum text;
    deleted_count integer;
BEGIN
    -- Same lock and order as core.migrations.run_migrations; no parallel migrator.
    PERFORM pg_catalog.set_config('lock_timeout', '5s', true);
    PERFORM pg_catalog.set_config('search_path', 'pg_catalog', true);
    PERFORM pg_catalog.pg_advisory_xact_lock(27700419163927396::bigint);
    IF pg_catalog.to_regclass('public.schema_migrations') IS NULL THEN
        RAISE EXCEPTION 'Migration ledger is missing; rollback requires reconciliation'
            USING ERRCODE = '55000';
    END IF;
    SELECT name, checksum INTO applied_name, applied_checksum
      FROM public.schema_migrations WHERE version = '0253' FOR UPDATE;
    index_oid := pg_catalog.to_regclass('public.uq_btps_wo_asset_version_reviewer');
    IF NOT FOUND THEN
        IF index_oid IS NOT NULL THEN
            RAISE EXCEPTION 'Untracked reviewer uniqueness index; rollback refused'
                USING ERRCODE = '55000';
        END IF;
        PERFORM pg_catalog.set_config('search_path', caller_search_path, true);
        PERFORM pg_catalog.set_config('lock_timeout', caller_lock_timeout, true);
        RETURN;
    END IF;
    IF applied_name IS DISTINCT FROM 'btps_r1_reviewer_uniqueness'
       OR applied_checksum IS DISTINCT FROM 'a26557990733b32c86035c055e542afec791c8238c9c72b51966dea050fcc55e' THEN
        RAISE EXCEPTION 'Reviewer uniqueness migration identity mismatch; rollback refused'
            USING ERRCODE = '55000';
    END IF;
    LOCK TABLE public.sunday_school_ai_formation_review_work_orders IN SHARE ROW EXCLUSIVE MODE;
    IF index_oid IS NULL THEN
        RAISE EXCEPTION 'Applied reviewer uniqueness index is missing; rollback requires reconciliation'
            USING ERRCODE = '55000';
    END IF;
    SELECT pg_catalog.jsonb_build_object(
        'table_oid', i.indrelid,
        'method', a.amname,
        'unique', i.indisunique,
        'immediate', i.indimmediate,
        'valid', i.indisvalid,
        'ready', i.indisready,
        'live', i.indislive,
        'primary', i.indisprimary,
        'exclusion', i.indisexclusion,
        'nulls_not_distinct', i.indnullsnotdistinct,
        'key_count', i.indnkeyatts,
        'attribute_count', i.indnatts,
        'relation_kind', c.relkind,
        'definition', pg_catalog.pg_get_indexdef(i.indexrelid)
    ) INTO actual_identity
      FROM pg_catalog.pg_index i
      JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
      JOIN pg_catalog.pg_am a ON a.oid = c.relam
     WHERE i.indexrelid = index_oid;
    IF actual_identity IS DISTINCT FROM pg_catalog.jsonb_build_object(
        'table_oid', 'public.sunday_school_ai_formation_review_work_orders'::regclass::oid,
        'method', 'btree',
        'unique', true,
        'immediate', true,
        'valid', true,
        'ready', true,
        'live', true,
        'primary', false,
        'exclusion', false,
        'nulls_not_distinct', false,
        'key_count', 4,
        'attribute_count', 4,
        'relation_kind', 'i',
        'definition', expected_definition
    ) THEN
        RAISE EXCEPTION 'Incompatible or incomplete reviewer uniqueness index; no automatic replacement'
            USING ERRCODE = '55000';
    END IF;
    DROP INDEX public.uq_btps_wo_asset_version_reviewer;
    DELETE FROM public.schema_migrations
     WHERE version = '0253' AND name = 'btps_r1_reviewer_uniqueness'
       AND checksum = 'a26557990733b32c86035c055e542afec791c8238c9c72b51966dea050fcc55e';
    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    IF deleted_count <> 1 THEN
        RAISE EXCEPTION 'Reviewer uniqueness ledger changed; rollback refused'
            USING ERRCODE = '55000';
    END IF;
    PERFORM pg_catalog.set_config('search_path', caller_search_path, true);
    PERFORM pg_catalog.set_config('lock_timeout', caller_lock_timeout, true);
END;
$rollback$;
