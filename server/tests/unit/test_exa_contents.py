import json
from http.client import IncompleteRead, LineTooLong
from urllib.error import URLError

import pytest

from rolewatch import exa_client


def test_fresh_results_preserve_input_identity_and_links(monkeypatch, exa_transport):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    url = 'https://revelo.com/job?ref=1'
    exa_transport.body = json.dumps({
        'results': [{'id': url, 'url': 'https://www.revelo.com/job?ref=1', 'title': 'AI Engineer',
                     'text': 'Apply [here](https://employer.com/apply)',
                     'extras': {'richLinks': [{'anchor': 'Apply now', 'url': 'https://employer.com/form'},
                                              {'anchor': 'Careers [open roles]', 'url': 'https://employer.com/jobs'},
                                              {'anchor': 'Private', 'url': 'https://127.0.0.1/jobs'}]}}],
        'statuses': [{'id': url, 'status': 'success', 'source': 'livecrawl'}],
    }).encode()
    pages = exa_client.get_live_pages([url], step="page_fetch")
    request = exa_transport.requests[0]
    assert request.full_url == 'https://api.exa.ai/contents'
    assert json.loads(request.data)['urls'] == [url]
    assert json.loads(request.data)['maxAgeHours'] == 0
    assert json.loads(request.data)['extras'] == {'links': 100, 'richLinks': 100}
    page = pages[url]
    assert page.url == 'https://www.revelo.com/job?ref=1'
    assert page.text == 'Apply [here](https://employer.com/apply)'
    assert page.links == (('Apply now', 'https://employer.com/form'), ('Careers [open roles]', 'https://employer.com/jobs'))


@pytest.mark.parametrize("error", [URLError("unavailable"), IncompleteRead(b"partial"), LineTooLong("header line")])
def test_failed_page_is_unverified_and_transport_failure_raises(monkeypatch, exa_transport, error):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    url = 'https://example.com/job'
    exa_transport.body = json.dumps({
        'results': [], 'statuses': [{'id': url, 'status': 'error'}],
    }).encode()
    assert exa_client.get_live_pages([url], step="page_fetch") == {}
    exa_transport.error = error
    with pytest.raises(exa_client.ContentsError) as failure:
        exa_client.get_live_pages([url], step="page_fetch")
    assert not failure.value.stop


def test_http_404_and_410_are_distinct_from_unavailable_pages(monkeypatch, exa_transport):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    urls = [f'https://example.com/job/{n}' for n in (404, 410, 500)]
    exa_transport.body = json.dumps({'results': [], 'statuses': [
        {'id': url, 'status': 'error', 'error': {'httpStatusCode': code}}
        for url, code in zip(urls, (404, 410, 500))]}).encode()
    assert exa_client.get_live_pages(urls, step="page_fetch") == {urls[0]: None, urls[1]: None}


def test_cross_host_result_is_a_lead_without_substituting_page_content(monkeypatch, exa_transport):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    requested = 'https://scale.com/careers/42'
    exa_transport.body = json.dumps({
        'results': [{'id': requested, 'url': 'https://unverified-job-board.com/careers/42',
                     'title': 'Engineer', 'text': 'We are hiring.'}],
        'statuses': [{'id': requested, 'status': 'success', 'source': 'livecrawl'}],
    }).encode()
    assert exa_client.get_live_pages([requested], step="page_fetch") == {
        requested: exa_client.PageRedirect('https://unverified-job-board.com/careers/42'),
    }


def test_shared_transport_preserves_stop_policy_for_search_and_contents(monkeypatch, exa_transport):
    from urllib.error import HTTPError
    from rolewatch import exa

    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    exa_transport.error = HTTPError('https://api.exa.ai', 429, '', {}, None)
    with pytest.raises(exa_client.ExaError) as search_error:
        exa.search('query', step="discovery_search")
    with pytest.raises(exa_client.ContentsError) as contents_error:
        exa_client.get_live_pages(['https://example.com/job'], step="page_fetch")
    assert search_error.value.stop is True
    assert contents_error.value.stop is True


def test_link_heavy_contents_batch_fits_the_endpoint_limit(monkeypatch, exa_transport, capsys):
    from rolewatch import exa

    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    urls = [f'https://example.com/job/{n}' for n in range(10)]
    links = [{'anchor': 'Apply for ' + 'X' * 200,
              'url': f'https://example.com/application/{n}?source=' + 'x' * 1600} for n in range(100)]
    exa_transport.body = json.dumps({
        'results': [{'id': url, 'url': url, 'text': 'x' * 50_000, 'extras': {'richLinks': links}} for url in urls],
        'statuses': [{'id': url, 'status': 'success'} for url in urls],
    }).encode()
    assert len(exa_transport.body) > 2_000_000
    assert list(exa_client.get_live_pages(urls, step="page_fetch")) == urls
    with pytest.raises(exa_client.ExaError, match="response exceeded the size limit"):
        exa.search('query', step="discovery_search")
    exa_transport.body = exa_transport.body.ljust(4_000_001)
    with pytest.raises(exa_client.ContentsResponseTooLarge, match="response exceeded the size limit"):
        exa_client.get_live_pages(urls, step="page_fetch")
    events = map(json.loads, capsys.readouterr().out.splitlines())
    assert [event["outcome"] for event in events if event.get("stage") == "exa_request"] == ["ok"] * 3


@pytest.mark.parametrize('body', [b'not json', b'{"error": "unavailable"}'])
def test_invalid_provider_responses_raise_in_both_flows(monkeypatch, exa_transport, body):
    from rolewatch import exa

    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    exa_transport.body = body
    with pytest.raises(exa_client.ExaError) as search_error:
        exa.search('query', step="discovery_search")
    with pytest.raises(exa_client.ContentsError):
        exa_client.get_live_pages(['https://example.com/job'], step="page_fetch")
    assert not search_error.value.stop
