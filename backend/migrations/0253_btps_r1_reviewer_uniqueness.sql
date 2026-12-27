-- 0253 candidate: additive database enforcement of the existing0252 invariant.
-- Canonical runner owns its transaction and checksum ledger. No data repair,
-- trigger/RLS change or production execution is implied by these source bytes.
-- Writes are serialized for index creation; lock refusal aborts atomically.
DO $migration$
DECLARE
    caller_search_path CONSTANT text := pg_catalog.current_setting('search_path');
    caller_lock_timeout CONSTANT text := pg_catalog.current_setting('lock_timeout');
    index_oid oid;
    actual_identity jsonb;
    expected_definition CONSTANT text := $definition$CREATE UNIQUE INDEX uq_btps_wo_asset_version_reviewer ON public.sunday_school_ai_formation_review_work_orders USING btree (asset_kind, asset_id, content_version, lower(btrim(assigned_reviewer))) WHERE ((assigned_reviewer IS NOT NULL) AND (assigned_reviewer <> '[erased]'::text))$definition$;
BEGIN
    -- Same lock and order as core.migrations.run_migrations; no parallel migrator.
    PERFORM pg_catalog.set_config('lock_timeout', '5s', true);
    PERFORM pg_catalog.set_config('search_path', 'pg_catalog', true);
    PERFORM pg_catalog.pg_advisory_xact_lock(27700419163927396::bigint);
    LOCK TABLE public.sunday_school_ai_formation_review_work_orders IN SHARE ROW EXCLUSIVE MODE;
    index_oid := pg_catalog.to_regclass('public.uq_btps_wo_asset_version_reviewer');
    IF index_oid IS NULL THEN
        CREATE UNIQUE INDEX uq_btps_wo_asset_version_reviewer
            ON public.sunday_school_ai_formation_review_work_orders USING btree (
                asset_kind, asset_id, content_version,
                pg_catalog.lower(pg_catalog.btrim(assigned_reviewer))
            )
            WHERE assigned_reviewer IS NOT NULL AND assigned_reviewer <> '[erased]';
        index_oid := 'public.uq_btps_wo_asset_version_reviewer'::regclass::oid;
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
    -- The canonical runner writes its unqualified ledger in this transaction.
    PERFORM pg_catalog.set_config('search_path', caller_search_path, true);
    PERFORM pg_catalog.set_config('lock_timeout', caller_lock_timeout, true);
END;
$migration$;
