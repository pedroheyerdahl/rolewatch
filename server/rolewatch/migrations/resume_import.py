"""Drop the profile fields only the retired résumé evidence import wrote."""


def drop_evidence(conn, _version):
    conn.execute("""
        UPDATE profile SET data = data - 'resume_evidence' || CASE WHEN data ? 'resume'
            THEN jsonb_build_object('resume', (data->'resume') - 'count') ELSE '{}' END
        WHERE data ? 'resume_evidence' OR data->'resume' ? 'count'
    """)
