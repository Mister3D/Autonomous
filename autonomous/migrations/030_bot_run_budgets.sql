-- Optional per-bot run budgets (0 = unlimited). When hit → budget_continue card
-- (human / API only — never auto_approve).
ALTER TABLE bots ADD COLUMN max_tool_calls INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bots ADD COLUMN max_wall_s INTEGER NOT NULL DEFAULT 0;
