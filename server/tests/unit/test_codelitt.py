import pytest

from rolewatch import collector, source_http

LIST = '''<main><a name="top"></a><a href="/careers/703dfbc6-7a71-4e39-9ffb-83d156a45fe0"><h3>Senior Data Platform Engineer</h3><p>Remote</p></a></main>'''
DETAIL = '''<main><a href="/careers/703dfbc6-7a71-4e39-9ffb-83d156a45fe0/apply">Apply now</a><article aria-label="Job description"><p>Remote position from LATAM.</p><p>Build Databricks systems.</p></article></main>'''
BOARD = 'https://hirelitt.codelitt.dev/careers'
SOURCE = {'kind': 'codelitt', 'url': BOARD, 'name': 'Codelitt'}


def test_collects_only_listed_employer_openings_and_preserves_description(monkeypatch):
    monkeypatch.setattr(source_http, 'fetch', lambda url, accept: (LIST if url == BOARD else DETAIL).encode())
    opening, = collector.collect(SOURCE)
    assert opening['title'] == 'Senior Data Platform Engineer'
    assert opening['url'] == BOARD + '/703dfbc6-7a71-4e39-9ffb-83d156a45fe0'
    assert 'Remote position from LATAM.' in opening['description']
    assert opening['workplace'] is None
    assert opening['location'] == 'Remote'
    assert opening['key'] == 'codelitt:hirelitt.codelitt.dev:careers:703dfbc6-7a71-4e39-9ffb-83d156a45fe0'
    assert opening['application_url'] == opening['url'] + '/apply'


def test_invalid_listing_or_missing_description_fails_without_marking_jobs_absent(monkeypatch):
    monkeypatch.setattr(source_http, 'fetch', lambda url, accept: b'<html>maintenance</html>')
    with pytest.raises(ValueError):
        collector.collect(SOURCE)
    monkeypatch.setattr(source_http, 'fetch', lambda url, accept: LIST.encode() if url == BOARD else b'<main>gone</main>')
    with pytest.raises(ValueError):
        collector.collect(SOURCE)


def test_missing_apply_link_is_not_invented(monkeypatch):
    detail = '<article aria-label="Job description"><p>Build data systems.</p></article>'
    monkeypatch.setattr(source_http, 'fetch', lambda url, accept: (LIST if url == BOARD else detail).encode())
    opening, = collector.collect(SOURCE)
    assert opening['application_url'] is None
