"""Give Workday a rolling crawl run of its own beside each slot's run of the other boards."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.crawl_runs ADD COLUMN scope text NOT NULL DEFAULT 'boards'
            CHECK (scope IN ('boards','workday'));
        COMMENT ON COLUMN rolewatch_index.crawl_runs.scope IS
            'What a scheduled run reads: every board but Workday, or Workday alone. A Workday run reads the least '
            'recently read sites first and hands over to the next slot''s run when that slot comes.';
        ALTER TABLE rolewatch_index.crawl_runs DROP CONSTRAINT crawl_runs_slot_key,
            ADD CONSTRAINT crawl_runs_slot_scope_key UNIQUE (slot, scope);
    """)
