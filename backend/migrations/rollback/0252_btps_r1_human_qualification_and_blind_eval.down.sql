-- Operator rollback only; application migration scanner excludes rollback/.
-- Fails closed with 23514 if any work-order, protocol, blind-slot, rating, or adjudication rows exist.
-- Atomically restores 0249 erasure registry and erase_user_data definitions when empty.
DO E'
DECLARE
    v_checked_at TIMESTAMPTZ := NOW()\x3b
BEGIN
    LOCK TABLE
        public.sunday_school_ai_formation_review_work_orders,
        public.sunday_school_ai_formation_blind_protocols,
        public.sunday_school_ai_formation_blind_slots,
        public.sunday_school_ai_formation_blind_ratings,
        public.sunday_school_ai_formation_blind_adjudications
    IN ACCESS EXCLUSIVE MODE\x3b

    IF EXISTS (SELECT 1 FROM public.sunday_school_ai_formation_review_work_orders)
       OR EXISTS (SELECT 1 FROM public.sunday_school_ai_formation_blind_protocols)
       OR EXISTS (SELECT 1 FROM public.sunday_school_ai_formation_blind_slots)
       OR EXISTS (SELECT 1 FROM public.sunday_school_ai_formation_blind_ratings)
       OR EXISTS (SELECT 1 FROM public.sunday_school_ai_formation_blind_adjudications) THEN
        RAISE EXCEPTION ''Cannot drop 0252 human qualification or blind-evaluation tables while history exists''
            USING ERRCODE = ''23514''\x3b
    END IF\x3b

    \x44ROP TRIGGER IF EXISTS btps_r1_blind_adjudication_insert_guard
        ON public.sunday_school_ai_formation_blind_adjudications\x3b
    \x44ROP TRIGGER IF EXISTS btps_r1_blind_adjudication_immutable_guard
        ON public.sunday_school_ai_formation_blind_adjudications\x3b
    \x44ROP TRIGGER IF EXISTS btps_r1_blind_rating_immutable_guard
        ON public.sunday_school_ai_formation_blind_ratings\x3b
    \x44ROP TRIGGER IF EXISTS btps_r1_blind_rating_insert_guard
        ON public.sunday_school_ai_formation_blind_ratings\x3b
    \x44ROP TRIGGER IF EXISTS btps_r1_blind_slot_guard
        ON public.sunday_school_ai_formation_blind_slots\x3b
    \x44ROP TRIGGER IF EXISTS btps_r1_blind_protocol_guard
        ON public.sunday_school_ai_formation_blind_protocols\x3b
    \x44ROP TRIGGER IF EXISTS btps_r1_wo_supersede_on_review
        ON public.sunday_school_ai_formation_content_reviews\x3b
    \x44ROP TRIGGER IF EXISTS btps_r1_wo_integrity_guard
        ON public.sunday_school_ai_formation_review_work_orders\x3b

    \x44ROP FUNCTION IF EXISTS public.btps_r1_blind_adjudication_insert_guard()\x3b
    \x44ROP FUNCTION IF EXISTS public.btps_r1_blind_immutable_guard()\x3b
    \x44ROP FUNCTION IF EXISTS public.btps_r1_blind_rating_insert_guard()\x3b
    \x44ROP FUNCTION IF EXISTS public.btps_r1_blind_slot_guard()\x3b
    \x44ROP FUNCTION IF EXISTS public.btps_r1_blind_protocol_guard()\x3b
    \x44ROP FUNCTION IF EXISTS public.btps_r1_wo_supersede_on_review()\x3b
    \x44ROP FUNCTION IF EXISTS public.btps_r1_wo_integrity_guard()\x3b

    \x44ROP TABLE public.sunday_school_ai_formation_blind_adjudications\x3b
    \x44ROP TABLE public.sunday_school_ai_formation_blind_ratings\x3b
    \x44ROP TABLE public.sunday_school_ai_formation_blind_slots\x3b
    \x44ROP TABLE public.sunday_school_ai_formation_blind_protocols\x3b
    \x44ROP TABLE public.sunday_school_ai_formation_review_work_orders\x3b

    EXECUTE $r_cols$
CREATE OR REPLACE FUNCTION erasure_non_email_identity_columns()
RETURNS TABLE(column_name text)
LANGUAGE sql
IMMUTABLE
AS ''
    SELECT unnest(ARRAY[
        ''''sender'''',
        ''''recipient'''',
        ''''requester'''',
        ''''addressee'''',
        ''''user_low'''',
        ''''user_high'''',
        ''''owner'''',
        ''''owner_email'''',
        ''''target_email'''',
        ''''reviewer_email'''',
        ''''reporter_email'''',
        ''''blocker_email'''',
        ''''blocked_email'''',
        ''''requester_user_id'''',
        ''''partner_user_id'''',
        ''''owner_user_id'''',
        ''''target_user_id'''',
        ''''partner''''
    ]::text[])
''
    $r_cols$\x3b

    EXECUTE $r_tbls$
CREATE OR REPLACE FUNCTION erasure_covered_identity_tables()
RETURNS TABLE(table_name text)
LANGUAGE sql
IMMUTABLE
AS ''
    SELECT unnest(ARRAY[
        ''''accountability_groups'''',
        ''''attention_accountability_relationships'''',
        ''''attention_groups'''',
        ''''attention_prayer_requests'''',
        ''''attention_share_snapshots'''',
        ''''care_actions'''',
        ''''chat_messages'''',
        ''''church_profiles'''',
        ''''churches'''',
        ''''digital_human_turn_audit'''',
        ''''direct_voice_rooms'''',
        ''''evangelism_contacts'''',
        ''''evangelism_prayer_logs'''',
        ''''formation_moderation_cases'''',
        ''''formation_tenants'''',
        ''''friendships'''',
        ''''group_messages'''',
        ''''mission_bridge_care_reminders'''',
        ''''mission_bridge_church_harm_profiles'''',
        ''''mission_bridge_family_communication_logs'''',
        ''''mission_bridge_family_crisis_plans'''',
        ''''mission_bridge_family_households'''',
        ''''mission_bridge_family_mental_health_profiles'''',
        ''''mission_bridge_ministry_family_profiles'''',
        ''''mission_bridge_reentry_profiles'''',
        ''''mission_prompt_registry'''',
        ''''organizations'''',
        ''''prayer_templates'''',
        ''''social_reports'''',
        ''''spiritual_partners'''',
        ''''sunday_school_ai_formation_content_reviews'''',
        ''''user_blocks'''',
        ''''users'''',
        ''''voice_group_members'''',
        ''''voice_groups''''
    ]::text[])
''
    $r_tbls$\x3b

    EXECUTE $r_erase$
CREATE OR REPLACE FUNCTION erase_user_data(p_email text)
RETURNS TABLE(table_name text, rows_deleted bigint)
LANGUAGE plpgsql
AS E''
DECLARE
    t text\\x3b
    n bigint\\x3b
    n_sub bigint\\x3b
    v_email text := lower(COALESCE(p_email, ''''''''))\\x3b
    v_uid text := NULL\\x3b
    r_fk record\\x3b
    mb_tbl text\\x3b
BEGIN
    IF to_regclass(''''users'''') IS NOT NULL THEN
        PERFORM 1 FROM users WHERE lower(email) = v_email FOR UPDATE\\x3b
        SELECT u.id::text INTO v_uid
        FROM users u
        WHERE lower(u.email) = v_email
        ORDER BY (u.email = p_email) DESC, u.id ASC
        LIMIT 1\\x3b
    END IF\\x3b

    IF to_regclass(''''user_tokens'''') IS NOT NULL THEN
        \x44ELETE FROM user_tokens WHERE lower(email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''user_tokens''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    FOR t IN SELECT p.table_name FROM personal_email_tables() p WHERE p.table_name <> ''''user_tokens'''' LOOP
        EXECUTE format(''''\x44ELETE FROM %I WHERE lower(email) = $1'''', t) USING v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := t\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END LOOP\\x3b

    FOR t IN SELECT u.table_name FROM personal_userid_tables() u LOOP
        IF to_regclass(''''users'''') IS NOT NULL THEN
            EXECUTE format(
                ''''\x44ELETE FROM %I WHERE lower(user_id::text) = $1 OR user_id::text IN (SELECT id::text FROM users WHERE lower(email) = $1)'''',
                t
            ) USING v_email\\x3b
        ELSE
            EXECUTE format(''''\x44ELETE FROM %I WHERE lower(user_id::text) = $1'''', t) USING v_email\\x3b
        END IF\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := t\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END LOOP\\x3b

    IF to_regclass(''''friendships'''') IS NOT NULL THEN
        \x44ELETE FROM friendships
        WHERE lower(requester) = v_email
           OR lower(addressee) = v_email
           OR lower(user_low) = v_email
           OR lower(user_high) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''friendships''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''chat_messages'''') IS NOT NULL THEN
        \x44ELETE FROM chat_messages
        WHERE lower(sender) = v_email OR lower(recipient) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''chat_messages''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''group_messages'''') IS NOT NULL THEN
        \x44ELETE FROM group_messages WHERE lower(sender) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''group_messages''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''voice_group_members'''') IS NOT NULL THEN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = COALESCE(current_schema(), ''''public'''')
              AND information_schema.columns.table_name = ''''voice_group_members''''
              AND column_name = ''''member_email''''
        ) THEN
            EXECUTE ''''\x44ELETE FROM voice_group_members WHERE lower(member_email) = $1'''' USING v_email\\x3b
            GET DIAGNOSTICS n = ROW_COUNT\\x3b
            table_name := ''''voice_group_members.member_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
        END IF\\x3b
    END IF\\x3b

    IF to_regclass(''''voice_groups'''') IS NOT NULL THEN
        \x44ELETE FROM voice_groups WHERE lower(owner) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''voice_groups''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
        IF to_regclass(''''voice_group_members'''') IS NOT NULL THEN
            \x44ELETE FROM voice_group_members WHERE group_id NOT IN (SELECT id FROM voice_groups)\\x3b
            GET DIAGNOSTICS n_sub = ROW_COUNT\\x3b
            table_name := ''''voice_group_members.orphans''''\\x3b rows_deleted := n_sub\\x3b RETURN NEXT\\x3b
        END IF\\x3b
    END IF\\x3b

    IF to_regclass(''''direct_voice_rooms'''') IS NOT NULL THEN
        \x44ELETE FROM direct_voice_rooms
        WHERE lower(user_low) = v_email OR lower(user_high) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''direct_voice_rooms''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''user_blocks'''') IS NOT NULL THEN
        \x44ELETE FROM user_blocks
        WHERE lower(blocker_email) = v_email OR lower(blocked_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''user_blocks''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''evangelism_prayer_logs'''') IS NOT NULL THEN
        \x44ELETE FROM evangelism_prayer_logs WHERE lower(owner_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''evangelism_prayer_logs''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''evangelism_contacts'''') IS NOT NULL THEN
        \x44ELETE FROM evangelism_contacts WHERE lower(owner_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''evangelism_contacts''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''spiritual_partners'''') IS NOT NULL THEN
        \x44ELETE FROM spiritual_partners
        WHERE lower(requester) = v_email OR lower(partner) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''spiritual_partners''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''attention_accountability_relationships'''') IS NOT NULL THEN
        \x44ELETE FROM attention_accountability_relationships
        WHERE lower(requester_user_id) = v_email
           OR lower(partner_user_id) = v_email
           OR (v_uid IS NOT NULL AND (requester_user_id = v_uid OR partner_user_id = v_uid))\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''attention_accountability_relationships''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''attention_prayer_requests'''') IS NOT NULL THEN
        \x44ELETE FROM attention_prayer_requests
        WHERE lower(owner_user_id) = v_email
           OR lower(target_user_id) = v_email
           OR (v_uid IS NOT NULL AND (owner_user_id = v_uid OR target_user_id = v_uid))\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''attention_prayer_requests''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''attention_share_snapshots'''') IS NOT NULL THEN
        \x44ELETE FROM attention_share_snapshots
        WHERE lower(owner_user_id) = v_email
           OR lower(target_user_id) = v_email
           OR (v_uid IS NOT NULL AND (owner_user_id = v_uid OR target_user_id = v_uid))\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''attention_share_snapshots''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''attention_groups'''') IS NOT NULL THEN
        \x44ELETE FROM attention_groups
        WHERE lower(owner_user_id) = v_email
           OR (v_uid IS NOT NULL AND owner_user_id = v_uid)\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''attention_groups''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''social_reports'''') IS NOT NULL THEN
        n := 0\\x3b
        \x44ELETE FROM social_reports WHERE lower(reporter_email) = v_email\\x3b
        GET DIAGNOSTICS n_sub = ROW_COUNT\\x3b
        n := n + n_sub\\x3b
        \x44ELETE FROM social_reports WHERE lower(target_email) = v_email AND status = ''''closed''''\\x3b
        GET DIAGNOSTICS n_sub = ROW_COUNT\\x3b
        n := n + n_sub\\x3b
        UPDATE social_reports SET target_email = ''''[erased]'''' WHERE lower(target_email) = v_email\\x3b
        GET DIAGNOSTICS n_sub = ROW_COUNT\\x3b
        n := n + n_sub\\x3b
        UPDATE social_reports SET reviewer_email = NULL WHERE lower(reviewer_email) = v_email\\x3b
        GET DIAGNOSTICS n_sub = ROW_COUNT\\x3b
        n := n + n_sub\\x3b
        table_name := ''''social_reports''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''care_actions'''') IS NOT NULL THEN
        \x44ELETE FROM care_actions WHERE lower(target_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        UPDATE care_actions SET actor_email = ''''[erased]'''' WHERE lower(actor_email) = v_email\\x3b
        GET DIAGNOSTICS n_sub = ROW_COUNT\\x3b
        table_name := ''''care_actions''''\\x3b rows_deleted := n + n_sub\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''digital_human_turn_audit'''') IS NOT NULL THEN
        \x44ELETE FROM digital_human_turn_audit WHERE lower(owner_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''digital_human_turn_audit''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    FOREACH mb_tbl IN ARRAY ARRAY[
        ''''mission_bridge_care_reminders'''',
        ''''mission_bridge_church_harm_profiles'''',
        ''''mission_bridge_family_communication_logs'''',
        ''''mission_bridge_family_crisis_plans'''',
        ''''mission_bridge_family_households'''',
        ''''mission_bridge_family_mental_health_profiles'''',
        ''''mission_bridge_ministry_family_profiles'''',
        ''''mission_bridge_reentry_profiles''''
    ] LOOP
        IF to_regclass(mb_tbl) IS NOT NULL THEN
            FOR r_fk IN
                SELECT c.conrelid::regclass::text AS child_tbl, a.attname AS fk_col
                FROM pg_constraint c
                JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                WHERE c.contype = ''''f''''
                  AND c.confrelid = to_regclass(mb_tbl)
                  AND array_length(c.conkey, 1) = 1
                  AND c.confdeltype <> ''''c''''
            LOOP
                EXECUTE format(
                    ''''\x44ELETE FROM %s WHERE %I IN (SELECT id FROM %I WHERE lower(owner_user_id) = $1 OR ($2 IS NOT NULL AND owner_user_id = $2))'''',
                    r_fk.child_tbl, r_fk.fk_col, mb_tbl
                ) USING v_email, v_uid\\x3b
            END LOOP\\x3b
            EXECUTE format(
                ''''\x44ELETE FROM %I WHERE lower(owner_user_id) = $1 OR ($2 IS NOT NULL AND owner_user_id = $2)'''',
                mb_tbl
            ) USING v_email, v_uid\\x3b
            GET DIAGNOSTICS n = ROW_COUNT\\x3b
            table_name := mb_tbl\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
        END IF\\x3b
    END LOOP\\x3b

    IF to_regclass(''''mission_prompt_registry'''') IS NOT NULL THEN
        UPDATE mission_prompt_registry SET owner = NULL WHERE lower(owner) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''mission_prompt_registry.owner''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''sunday_school_ai_formation_content_reviews'''') IS NOT NULL THEN
        UPDATE sunday_school_ai_formation_content_reviews
        SET reviewer_email = ''''[erased]''''
        WHERE lower(reviewer_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''sunday_school_ai_formation_content_reviews.reviewer_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''formation_moderation_cases'''') IS NOT NULL THEN
        \x44ELETE FROM formation_moderation_cases WHERE lower(reporter_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''formation_moderation_cases''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''accountability_groups'''') IS NOT NULL THEN
        UPDATE accountability_groups SET created_by_email = '''''''' WHERE lower(created_by_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''accountability_groups.created_by_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b
    IF to_regclass(''''church_profiles'''') IS NOT NULL THEN
        UPDATE church_profiles SET created_by_email = '''''''' WHERE lower(created_by_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''church_profiles.created_by_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b
    IF to_regclass(''''churches'''') IS NOT NULL THEN
        UPDATE churches SET owner_email = '''''''' WHERE lower(owner_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''churches.owner_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b
    IF to_regclass(''''formation_tenants'''') IS NOT NULL THEN
        UPDATE formation_tenants SET owner_email = '''''''' WHERE lower(owner_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''formation_tenants.owner_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b
    IF to_regclass(''''organizations'''') IS NOT NULL THEN
        UPDATE organizations SET owner_email = '''''''' WHERE lower(owner_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''organizations.owner_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b
    IF to_regclass(''''prayer_templates'''') IS NOT NULL THEN
        UPDATE prayer_templates SET created_by_email = '''''''' WHERE lower(created_by_email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''prayer_templates.created_by_email''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    IF to_regclass(''''users'''') IS NOT NULL THEN
        \x44ELETE FROM users WHERE lower(email) = v_email\\x3b
        GET DIAGNOSTICS n = ROW_COUNT\\x3b
        table_name := ''''users''''\\x3b rows_deleted := n\\x3b RETURN NEXT\\x3b
    END IF\\x3b

    RETURN\\x3b
END\\x3b
''
    $r_erase$\x3b
END\x3b
' LANGUAGE plpgsql;
