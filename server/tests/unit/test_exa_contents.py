import json
from urllib.error import URLError

import pytest

from rolewatch import exa_client


def test_fresh_results_preserve_input_identity_and_links(monkeypatch, exa_transport):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    url = 'https://revelo.com/job?ref=1'
    exa_transport.body = json.dumps({
        'results': [{'id': url, 'url': 'https://www.revelo.com/job?ref=1', 'title': 'AI Engineer',
                     'text': 'Apply [here](https://employer.test/apply)',
                     'extras': {'richLinks': [{'anchor': 'Apply now', 'url': 'https://employer.test/form'},
                                              {'anchor': 'Careers', 'url': 'https://employer.test/jobs'}]}}],
        'statuses': [{'id': url, 'status': 'success', 'source': 'livecrawl'}],
    }).encode()
    pages = exa_client.get_live_pages([url, url + "x" * 2048])
    request = exa_transport.requests[0]
    assert request.full_url == 'https://api.exa.ai/contents'
    assert json.loads(request.data)['urls'] == [url]
    assert json.loads(request.data)['maxAgeHours'] == 0
    assert pages == {url: ('Apply [here](https://employer.test/apply)\n[Apply now](https://employer.test/form)\n[Careers](https://employer.test/jobs)', 'AI Engineer')}


def test_failed_page_is_unverified_and_transport_failure_raises(monkeypatch, exa_transport):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    url = 'https://example.test/job'
    exa_transport.body = json.dumps({
        'results': [], 'statuses': [{'id': url, 'status': 'error'}],
    }).encode()
    assert exa_client.get_live_pages([url]) == {}
    exa_transport.error = URLError('unavailable')
    with pytest.raises(exa_client.ContentsError):
        exa_client.get_live_pages([url])


def test_http_404_and_410_are_distinct_from_unavailable_pages(monkeypatch, exa_transport):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    urls = [f'https://example.test/job/{n}' for n in (404, 410, 500)]
    exa_transport.body = json.dumps({'results': [], 'statuses': [
        {'id': url, 'status': 'error', 'error': {'httpStatusCode': code}}
        for url, code in zip(urls, (404, 410, 500))]}).encode()
    assert exa_client.get_live_pages(urls) == {urls[0]: None, urls[1]: None}


def test_live_results_cannot_supply_content_from_a_different_host(monkeypatch, exa_transport):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    requested = 'https://scale.com/careers/42'
    exa_transport.body = json.dumps({
        'results': [{'id': requested, 'url': 'https://unverified-job-board.com/careers/42',
                     'title': 'Engineer', 'text': 'We are hiring.'}],
        'statuses': [{'id': requested, 'status': 'success', 'source': 'livecrawl'}],
    }).encode()
    assert exa_client.get_live_pages([requested]) == {}


def test_shared_transport_preserves_stop_policy_for_search_and_contents(monkeypatch, exa_transport):
    from urllib.error import HTTPError
    from rolewatch import exa

    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    exa_transport.error = HTTPError('https://api.exa.ai', 429, '', {}, None)
    with pytest.raises(exa_client.ExaError) as search_error:
        exa.search('query')
    with pytest.raises(exa_client.ContentsError) as contents_error:
        exa_client.get_live_pages(['https://example.test/job'])
    assert search_error.value.stop is True
    assert contents_error.value.stop is True


@pytest.mark.parametrize('body', [b'not json', b'x' * 2_000_001, b'{"error": "unavailable"}'])
def test_invalid_provider_responses_raise_in_both_flows(monkeypatch, exa_transport, body):
    from rolewatch import exa

    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    exa_transport.body = body
    with pytest.raises(exa_client.ExaError) as search_error:
        exa.search('query')
    with pytest.raises(exa_client.ContentsError):
        exa_client.get_live_pages(['https://example.test/job'])
    assert not search_error.value.stop
