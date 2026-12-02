from rolewatch.store import employer_suppression, lead_suppression, record_status, settle_run


class Result:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class StatusConn:
    def __init__(self, status):
        self.status = status
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return Result({"status": self.status} if sql.startswith("SELECT status") and self.status else None)


def test_status_events_are_recorded_only_for_a_change_to_a_known_job():
    unchanged = StatusConn("Submitted")
    assert record_status(unchanged, "job", "Submitted")
    assert len(unchanged.calls) == 1

    changed = StatusConn("Not applied yet")
    assert record_status(changed, "job", "Submitted")
    assert any("application_events" in sql for sql, _ in changed.calls)

    assert not record_status(StatusConn(None), "missing", "Submitted")


class SettleConn:
    def __init__(self, pending, sources=({"state": "error"},), state="screening"):
        self.pending = pending
        self.state = state
        self.sources = list(sources)
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if sql.startswith("SELECT sources"):
            return Result({"sources": self.sources, "state": self.state, "kind": "search"})
        if "'queued','running'" in sql:
            return Result({"ok": 1} if self.pending else None)
        return Result()


def test_a_run_stays_screening_until_assessments_finish_then_reports_failures():
    def settled(**options):
        conn = SettleConn(**options)
        settle_run(conn, "run")
        return conn.calls[-1][1][0]

    assert settled(pending=True) == "screening"
    assert settled(pending=False) == "partial"
    assert settled(pending=False, sources=[{"state": "ok"}]) == "complete"
    # An assessment finishing must not close a run that is queued to collect again.
    interrupted = SettleConn(pending=False, state="queued")
    settle_run(interrupted, "run")
    assert len(interrupted.calls) == 1
    # A run that collected nothing did not succeed.
    assert settled(pending=False, sources=[]) == "partial"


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
            return Result({"ok": True} if self.aliases.intersection((params[0].lower(), params[1])) else None)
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
