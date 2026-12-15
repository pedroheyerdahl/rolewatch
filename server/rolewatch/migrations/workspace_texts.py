"""Workspace jobs and saved assessment inputs name their posting's description, a shared text (index_text), instead
of each keeping a copy, and a job leaves an index posting's board payload to its version (store.JOB_CONTENT)."""
from itertools import batched

from psycopg.types.json import Jsonb

from .. import index_text
from ..boards import ats_lead, stored_inputs
from ..index_version import INDEX_BOARD_VERSION

DESCRIPTIONS = {"jobs": "posting->'description'", "assessments": "input#>'{posting,description}'"}
# The digest index_text gives a text, computed where the text is.
DIGEST = "CASE WHEN jsonb_typeof({0})='string' THEN sha256(convert_to({0}#>>'{{}}','UTF8')) END"


def migrate(conn, _version):
    # Each statement is seconds to a few minutes on production; one that runs longer than this is not going to plan.
    conn.execute("SET LOCAL statement_timeout = '10min'")
    # Most texts are stored before the tables lock, so requests wait only for the rewrite.
    _store_texts(conn)
    conn.execute("LOCK TABLE jobs, assessments IN ACCESS EXCLUSIVE MODE")
    _store_texts(conn)
    _project_payloads(conn)
    job, assessment = (DIGEST.format(description) for description in DESCRIPTIONS.values())
    # Each table is rewritten once, which also returns the space of the copies it drops. A text that is not stored
    # fails its foreign key, and the whole upgrade with it.
    conn.execute(f"""
        -- A saved skill analysis names its posting's text by the digest the job now carries.
        UPDATE application_skill_analysis s
        SET fingerprint=left(s.fingerprint,-32) || encode({job},'hex')
        FROM jobs WHERE (jobs.workspace_id,jobs.id)=(s.workspace_id,s.job_id)
          AND right(s.fingerprint,32)=md5(posting->>'description');

        ALTER TABLE jobs ALTER COLUMN posting_published DROP EXPRESSION IF EXISTS;
        ALTER TABLE jobs ADD COLUMN description_digest bytea;
        ALTER TABLE jobs
            ALTER COLUMN description_digest TYPE bytea USING {job},
            ALTER COLUMN posting TYPE jsonb USING CASE WHEN posting ? '{INDEX_BOARD_VERSION}'
                THEN posting - '{{description,raw}}'::text[]
                     || CASE WHEN COALESCE(posting#>'{{raw,publisher}}','null') NOT IN ('null','{{}}')
                             THEN jsonb_build_object('raw',jsonb_build_object('publisher',posting#>'{{raw,publisher}}'))
                             ELSE '{{}}' END
                ELSE posting - 'description' END;
        ALTER TABLE jobs
            ADD CONSTRAINT jobs_description_text FOREIGN KEY (description_digest) REFERENCES rolewatch_index.texts,
            -- A release from before this upgrade would save the copy again, and screen a job read without its text.
            ADD CONSTRAINT jobs_description_is_a_text CHECK (NOT posting ? 'description');
        CREATE INDEX jobs_description_digest ON jobs (description_digest);

        ALTER TABLE assessments ADD COLUMN description_digest bytea;
        ALTER TABLE assessments
            ALTER COLUMN description_digest TYPE bytea USING {assessment},
            ALTER COLUMN input TYPE jsonb USING input #- '{{posting,description}}';
        ALTER TABLE assessments
            ADD CONSTRAINT assessments_description_text FOREIGN KEY (description_digest)
                REFERENCES rolewatch_index.texts,
            ADD CONSTRAINT assessments_description_is_a_text
                CHECK (NOT COALESCE(input->'posting' ? 'description',false));
        CREATE INDEX assessments_description_digest ON assessments (description_digest);

        -- A workspace stores the text of a posting it saves (index_text.save); the row lock it takes on a stored
        -- text needs an update privilege.
        GRANT INSERT, UPDATE (digest) ON rolewatch_index.texts TO rolewatch_workspace;
        SET LOCAL statement_timeout = '60s';
    """)


def _store_texts(conn):
    for table, description in DESCRIPTIONS.items():
        with conn.cursor(f"{table}_texts") as rows:
            rows.itersize = 1000
            # OFFSET 0 has each row's digest computed once, before the join: joined on the expression, a plan that
            # misjudges the texts table hashes every description again for each stored text.
            rows.execute(f"""SELECT d.text FROM (
                    SELECT {description}#>>'{{}}' AS text,{DIGEST.format(description)} AS digest FROM {table}
                    WHERE jsonb_typeof({description})='string' OFFSET 0) d
                WHERE NOT EXISTS (SELECT FROM rolewatch_index.texts t WHERE t.digest=d.digest)""")
            for page in batched(rows, 1000):
                index_text.save(conn, [row["text"] for row in page])


def _project_payloads(conn):
    """Cut the board payload of each job the index does not hold to the fields some reader uses, as the index stores
    payloads. The rest repeats the description."""
    with conn.cursor("job_payloads") as rows:
        rows.execute(f"""SELECT workspace_id,id,posting->>'url' AS url,posting->>'key' AS key,posting->'raw' AS raw
                         FROM jobs
                         WHERE NOT posting ? '{INDEX_BOARD_VERSION}' AND jsonb_typeof(posting->'raw')='object'""")
        for page in batched(rows, 500):
            projected = []
            for row in page:
                lead = ats_lead(row["url"] or "")
                raw = stored_inputs(lead[0]["kind"] if lead else (row["key"] or "").split(":", 1)[0], row["raw"])
                if raw != row["raw"]:
                    projected.append((Jsonb(raw), row["workspace_id"], row["id"]))
            conn.cursor().executemany(
                "UPDATE jobs SET posting=jsonb_set(posting,'{raw}',%s) WHERE (workspace_id,id)=(%s,%s)", projected)
