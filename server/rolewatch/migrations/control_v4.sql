ALTER TABLE rolewatch_control.invite_requests ADD COLUMN IF NOT EXISTS notification_due_at timestamptz;
