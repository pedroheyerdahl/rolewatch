from rolewatch.api import ApplicationRequest
from rolewatch.store import employer_suppression, lead_suppression, settle_run, update_application


class Result:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class ApplicationConn:
    def __init__(self, status="Submitted"):
        self.status = status
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if sql.startswith("SELECT status FROM jobs"):
            return Result({"status": self.status})
        return Result()


def test_application_omitted_follow_up_is_preserved_and_explicit_null_is_saved():
    omitted = ApplicationConn()
    assert update_application(omitted, "job", ApplicationRequest()) == "Submitted"
    assert len(omitted.calls) == 1

    clear = ApplicationConn()
    assert update_application(clear, "job", ApplicationRequest(follow_up_on=None)) == "Submitted"
    update_sql, params = clear.calls[1]
    assert "follow_up_on=CASE" in update_sql
    assert params[2:4] == (True, None)
    assert not any("application_events" in sql for sql, _ in clear.calls)


class SettleConn:
    def __init__(self, pending):
        self.pending = pending
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if sql.startswith("SELECT kind,sources"):
            return Result({"kind": "search", "sources": [{"state": "error"}]})
        if "count(*) AS n" in sql:
            return Result({"n": self.pending})
        if "discovery_leads" in sql or "assessments" in sql:
            return Result(None)
        return Result()


def test_combined_search_stays_screening_until_assessments_finish_then_keeps_partial_failure():
    conn = SettleConn(pending=2)
    settle_run(conn, "run")
    assert conn.calls[-1][1][0] == "screening"

    conn = SettleConn(pending=0)
    settle_run(conn, "run")
    assert conn.calls[-1][1][0] == "partial"


class ExclusionConn:
    def __init__(self, *, known=False, status=None, aliases=()):
        self.known = known
        self.status = status
        self.aliases = set(aliases)

    def execute(self, sql, params=()):
        if sql.startswith("SELECT status FROM jobs"):
            return Result({"status": self.status} if self.status else None)
        if sql.startswith("SELECT 1 FROM known_jobs"):
            return Result({"ok": True} if self.known else None)
        if sql.startswith("SELECT 1 FROM employer_exclusions"):
            return Result({"ok": True} if params[0] in self.aliases else None)
        if sql.startswith("SELECT name FROM employer_exclusions"):
            return ResultRows([{"name": alias} for alias in self.aliases if alias.startswith("domain:")])
        raise AssertionError(sql)


class ResultRows(Result):
    def fetchall(self):
        return self.row


def test_known_jobs_and_exact_employer_or_domain_exclusions_suppress_without_blocking_tracked_refresh():
    posting = {"key": "feed:role", "company": "Acme", "url": "https://jobs.example.org/role"}
    assert employer_suppression(ExclusionConn(known=True), posting) == "known"
    assert employer_suppression(ExclusionConn(status="Submitted", known=True), posting) == "known"
    assert employer_suppression(ExclusionConn(status="Submitted"), posting) == "tracked"
    assert employer_suppression(ExclusionConn(aliases=("acme",)), posting) == "excluded"
    domains = ExclusionConn(aliases=("domain:example.org",))
    assert lead_suppression(domains, "https://careers.example.org/role") == "excluded"
    assert lead_suppression(domains, "https://notexample.org/role") is None
