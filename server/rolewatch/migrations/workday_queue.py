"""Give Workday a rolling crawl run of its own beside each slot's run of the other boards, and reread known details
by their age rather than by the slot's turn, which a site read on some slots only could miss every time."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.crawl_runs ADD COLUMN scope text NOT NULL DEFAULT 'boards'
            CHECK (scope IN ('boards','workday'));
        COMMENT ON COLUMN rolewatch_index.crawl_runs.scope IS
            'What a scheduled run reads: every board but Workday, or Workday alone. A Workday run reads the least '
            'recently read sites first and hands over to the next slot''s run when that slot comes.';
        ALTER TABLE rolewatch_index.crawl_runs DROP CONSTRAINT crawl_runs_slot_key,
            ADD CONSTRAINT crawl_runs_slot_scope_key UNIQUE (slot, scope);
        ALTER TABLE rolewatch_index.posting_presence ADD COLUMN detail_read_at timestamptz NOT NULL DEFAULT now();
        COMMENT ON COLUMN rolewatch_index.posting_presence.detail_read_at IS
            'When a crawl last fetched this posting''s details. A detail board rereads them once they are 5 days old.';
        ALTER TABLE rolewatch_index.leads ADD COLUMN detail_read_at timestamptz NOT NULL DEFAULT now();
        COMMENT ON COLUMN rolewatch_index.leads.detail_read_at IS
            'When a crawl last fetched this ad''s page. An aggregator rereads it once it is 5 days old.';
        -- Spread the first rereads over five days, as the slot turns did, so no crawl rereads every known posting.
        UPDATE rolewatch_index.posting_presence
        SET detail_read_at=now()-mod(abs(hashtext(posting_key)::bigint),10)*interval '12 hours';
        UPDATE rolewatch_index.leads SET detail_read_at=now()-mod(abs(hashtext(key)::bigint),10)*interval '12 hours';
    """)


def add_exact_check_time(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.posting_presence ADD COLUMN exact_checked_at timestamptz;
        COMMENT ON COLUMN rolewatch_index.posting_presence.exact_checked_at IS
            'When the last authoritative Workday closure check began, whether it found the posting live or gone.';
    """)
