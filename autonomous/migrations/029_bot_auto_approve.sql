-- Per-bot auto-approve of positive human waits (desk Allow, vault access grant, ask_approval Accept).
-- Does not fill credential forms, clarify answers, or delete confirmations.
ALTER TABLE bots ADD COLUMN auto_approve INTEGER NOT NULL DEFAULT 0;
