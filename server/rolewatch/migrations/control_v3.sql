ALTER TABLE rolewatch_control.invite_requests ADD COLUMN IF NOT EXISTS source text;
ALTER TABLE rolewatch_control.workspaces ADD COLUMN IF NOT EXISTS invite_source text;
