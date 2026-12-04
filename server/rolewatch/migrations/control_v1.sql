CREATE TABLE IF NOT EXISTS rolewatch_control.workspaces (
    id uuid PRIMARY KEY, auth_subject text NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS rolewatch_control.invitations (
    email text PRIMARY KEY, accepted_by text REFERENCES rolewatch_control.workspaces(auth_subject));
CREATE TABLE IF NOT EXISTS rolewatch_control.invite_requests (
    email text PRIMARY KEY, requested_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE rolewatch_control.invitations
    ADD COLUMN IF NOT EXISTS email_sent_at timestamptz,
    ADD COLUMN IF NOT EXISTS approved_at timestamptz;
ALTER TABLE rolewatch_control.invite_requests ADD COLUMN IF NOT EXISTS declined_at timestamptz;
CREATE TABLE IF NOT EXISTS rolewatch_control.migration_targets (version integer PRIMARY KEY);
ALTER TABLE rolewatch_control.workspaces
    ADD COLUMN IF NOT EXISTS email text,
    ADD COLUMN IF NOT EXISTS joined_at timestamptz,
    ADD COLUMN IF NOT EXISTS blocked_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_activity_at timestamptz;
ALTER TABLE rolewatch_control.workspaces ALTER COLUMN joined_at SET DEFAULT now();
UPDATE rolewatch_control.workspaces w SET email=i.email
    FROM rolewatch_control.invitations i WHERE i.accepted_by=w.auth_subject AND w.email IS NULL;
CREATE TABLE IF NOT EXISTS rolewatch_control.provider_usage (
    workspace_id uuid REFERENCES rolewatch_control.workspaces(id),
    day date,
    provider text,
    calls bigint NOT NULL DEFAULT 0,
    input_tokens bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    estimated_dollars numeric,
    PRIMARY KEY (workspace_id, day, provider)
);
CREATE INDEX IF NOT EXISTS provider_usage_day_provider ON rolewatch_control.provider_usage(day, provider);
CREATE TABLE IF NOT EXISTS rolewatch_control.workspace_admin_actions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES rolewatch_control.workspaces(id),
    admin_subject text NOT NULL,
    blocked boolean NOT NULL,
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS workspace_admin_actions_latest
    ON rolewatch_control.workspace_admin_actions(workspace_id, id DESC);
