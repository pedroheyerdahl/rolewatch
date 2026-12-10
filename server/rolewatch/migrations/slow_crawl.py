"""Give sites that read every posting's page a rolling crawl run of their own, so the other boards' run ends, settles
and is scored every slot."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.crawl_runs DROP CONSTRAINT crawl_runs_scope_check,
            ADD CONSTRAINT crawl_runs_scope_check CHECK (scope IN ('boards','slow','workday'));
        COMMENT ON COLUMN rolewatch_index.crawl_runs.scope IS
            'What a scheduled run reads: the boards, the slow sites (index_store.SLOW_KINDS) or Workday. A slow sites '
            'or Workday run reads the least recently read sites first and hands over to the next slot''s run when '
            'that slot comes.';
    """)
