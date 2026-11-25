import json
from unittest.mock import patch
from urllib.error import URLError

import pytest

from rolewatch import exa_contents


def test_fresh_results_preserve_input_identity_and_links(monkeypatch):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    url = 'https://revelo.com/job?ref=1'
    with patch.object(exa_contents.OPENER, 'open') as opener:
        opener.return_value.__enter__.return_value.read.return_value = json.dumps({
            'results': [{'id': url, 'url': url, 'title': 'AI Engineer',
                         'text': 'Apply [here](https://employer.test/apply)',
                         'extras': {'richLinks': [{'anchor': 'Apply now', 'url': 'https://employer.test/form'},
                                                  {'anchor': 'Careers', 'url': 'https://employer.test/jobs'}]}}],
            'statuses': [{'id': url, 'status': 'success', 'source': 'livecrawl'}],
        }).encode()
        pages = exa_contents.get_live_pages([url])
        request = opener.call_args.args[0]
        assert request.full_url == 'https://api.exa.ai/contents'
        assert json.loads(request.data)['maxAgeHours'] == 0
        assert pages == {url: ('Apply [here](https://employer.test/apply)\n[Apply now](https://employer.test/form)', 'AI Engineer')}


def test_failed_page_is_unverified_and_transport_failure_raises(monkeypatch):
    monkeypatch.setenv('EXA_API_KEY', 'fixture')
    url = 'https://example.test/job'
    with patch.object(exa_contents.OPENER, 'open') as opener:
        opener.return_value.__enter__.return_value.read.return_value = json.dumps({
            'results': [], 'statuses': [{'id': url, 'status': 'error'}],
        }).encode()
        assert exa_contents.get_live_pages([url]) == {}
        opener.side_effect = URLError('unavailable')
        with pytest.raises(exa_contents.ContentsError):
            exa_contents.get_live_pages([url])
