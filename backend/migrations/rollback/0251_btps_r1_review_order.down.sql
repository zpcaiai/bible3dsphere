-- Operator rollback only; the application scanner excludes rollback/.
-- One atomic statement keeps the guard inseparable from every removal, even
-- when the caller has not configured stop-on-error for a SQL script client.
DO $rollback$
BEGIN
    LOCK TABLE public.sunday_school_ai_formation_content,
        public.sunday_school_ai_formation_content_reviews IN ACCESS EXCLUSIVE MODE;

    IF EXISTS (
        SELECT 1 FROM public.sunday_school_ai_formation_content_reviews
        WHERE event_seq IS NOT NULL
    ) OR EXISTS (
        SELECT 1 FROM public.sunday_school_ai_formation_content
        WHERE review_event_seq_counter <> 0
    ) THEN
        RAISE EXCEPTION 'Cannot remove accepted review order or counter history'
            USING ERRCODE = '23514';
    END IF;

    DROP TRIGGER btps_r1_review_immutable_event
        ON public.sunday_school_ai_formation_content_reviews;
    DROP TRIGGER btps_r1_review_assign_order
        ON public.sunday_school_ai_formation_content_reviews;
    DROP TRIGGER btps_r1_review_counter_no_decrease
        ON public.sunday_school_ai_formation_content;

    DROP FUNCTION public.btps_r1_review_immutable_event();
    DROP FUNCTION public.btps_r1_review_assign_order();
    DROP FUNCTION public.btps_r1_review_counter_no_decrease();
    DROP INDEX public.idx_ai_formation_review_event_seq;

    ALTER TABLE public.sunday_school_ai_formation_content_reviews
        DROP COLUMN event_seq;
    ALTER TABLE public.sunday_school_ai_formation_content
        DROP COLUMN review_event_seq_counter;
END;
$rollback$;
