from rolewatch import boards, source_http


def test_harvest_finds_boards_of_a_new_adapter_with_no_edit_to_the_harvester(monkeypatch):
    import re

    from rolewatch import index_harvest
    from rolewatch.boards.common import Adapter

    adapter = Adapter((re.compile(r"([a-z0-9-]+)\.acmeats\.example"), re.compile(r"/(jobs)/?")),
                      opening=(r"/jobs/(?P<req>\d+)", "https://{host}/jobs", None),
                      search_domains=("acmeats.example",))
    monkeypatch.setitem(boards.ADAPTERS, "acmeats", adapter)
    assert "acmeats.example" in index_harvest.harvest_domains()
    assert index_harvest.candidate_board("https://globex.acmeats.example/jobs/42") == {
        "kind": "acmeats", "url": "https://globex.acmeats.example/jobs", "name": "globex"}
    # Board index pages resolve too.
    assert index_harvest.candidate_board("https://jobs.lever.co/acme")["url"] == "https://api.lever.co/v0/postings/acme"



def test_harvest_reads_only_index_blocks_that_can_hold_a_harvested_domain(monkeypatch):
    import gzip
    from io import BytesIO

    from rolewatch import index_harvest

    def capture(surt, url):
        return f'{surt} 20261110000000 {{"url": "{url}", "status": "200"}}'

    blocks = [[capture("co,lever,api)/v0", "https://api.lever.co/v0")],
              [capture("co,lever,dash)/", "https://dash.lever.co/")],
              [capture("co,lever,jobs)/acme", "https://jobs.lever.co/acme"),
               capture("co,lever,jobsearch)/x", "https://jobsearch.lever.co/x")],
              [capture("co,lever,jobs)/globex/1a2b", "http://jobs.lever.co/globex/1a2b"),
               capture("com,example)/", "https://example.com/")],
              [capture("com,zeta)/", "https://zeta.com/")]]
    files, cluster, offset = b"", [], 0
    for number, lines in enumerate(blocks):
        body = gzip.compress("\n".join(lines).encode())
        cluster.append(f"{lines[0].split(' ')[0]} 20261110000000\tcdx-00000.gz\t{offset}\t{len(body)}\t{number}\n")
        files, offset = files + body, offset + len(body)
    reads = []

    def read(url, parse, *, headers=(), stream=False):
        if url.endswith("cluster.idx"):
            return parse(BytesIO("".join(cluster).encode()))
        start, end = map(int, dict(headers)["Range"].removeprefix("bytes=").split("-"))
        reads.append(start)
        return parse(files[start:end + 1])

    monkeypatch.setattr(index_harvest, "_read", read)
    assert list(index_harvest.captured_urls("CC-MAIN-2026-47", ["jobs.lever.co"])) == [
        "https://jobs.lever.co/acme", "https://jobs.lever.co/globex/1a2b"]
    # The first block ends before the domain could start, and the last starts after it.
    assert len(reads) == 3


def test_harvest_reads_an_index_block_again_when_the_reply_is_cut_short(monkeypatch):
    import gzip

    from rolewatch import index_harvest

    body = gzip.compress(b"block")
    replies = iter([body[:-5], body])
    monkeypatch.setattr(source_http, "read_response", lambda *_: next(replies))
    monkeypatch.setattr(index_harvest, "sleep", lambda _: None)
    assert index_harvest._read("https://data.commoncrawl.org/block", gzip.decompress) == b"block"


def test_harvest_reads_an_index_file_again_when_its_stream_ends_early(monkeypatch):
    from io import BytesIO

    from rolewatch import index_harvest

    class Stream(BytesIO):
        def __init__(self, body, missing):
            super().__init__(body)
            self.length = missing

    streams = iter([Stream(b"a\n", 40), Stream(b"a\nb\n", 0)])
    monkeypatch.setattr(source_http.OPENER, "open", lambda *_, **__: next(streams))
    monkeypatch.setattr(index_harvest, "sleep", lambda _: None)
    assert index_harvest._read("https://data.commoncrawl.org/cluster.idx", list, stream=True) == [b"a\n", b"b\n"]


def test_harvest_takes_the_newest_wdc_release_and_skips_years_not_yet_published(monkeypatch):
    from datetime import datetime
    from urllib.error import HTTPError

    from rolewatch import index_harvest

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, tzinfo=tz)

    def read(url, parse, **_options):
        if "/2024-12/" not in url:
            raise HTTPError(url, 403, "Forbidden", {}, None)  # The server's answer for an unpublished release.
        return parse(b"p")

    monkeypatch.setattr(index_harvest, "datetime", Now)
    monkeypatch.setattr(index_harvest, "_read", read)
    assert index_harvest.newest_wdc_release() == "WDC-2024-12"


def test_a_failed_validation_frees_what_its_frames_held_without_a_full_collection(monkeypatch):
    import gc
    import weakref

    from rolewatch import index_harvest

    class Body:
        pass

    bodies = []

    def fails(_board):
        body = Body()  # A sitemap body the read had in hand.
        bodies.append(weakref.ref(body))
        errors = []
        try:
            raise ValueError("lists no job sitemap")
        except ValueError as error:
            errors.append(error)  # The failure now holds the frame that holds it, as jsonld.discover's does.
        raise errors[0]

    monkeypatch.setattr(index_harvest, "_validate", fails)
    gc.disable()
    try:
        assert index_harvest._read_outcome({"kind": "jsonld"}) == "invalid"
        assert bodies[0]() is None
    finally:
        gc.enable()
