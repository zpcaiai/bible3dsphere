-- Scoped rollback; never remove the pre-existing spiritual memory store.
DROP TABLE IF EXISTS jdt_playback_receipts;
DROP TABLE IF EXISTS jdt_tool_audit;
DROP TABLE IF EXISTS jdt_memory_items;
DROP TABLE IF EXISTS jdt_memory_consent;
