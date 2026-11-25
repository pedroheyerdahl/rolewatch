import pytest

from rolewatch.web_postings import public_url, verify_page


def test_public_url_preserves_identity_and_removes_tracking():
    assert public_url('https://Jobs.Example.com/role?id=42&utm_source=x#apply') == 'https://jobs.example.com/role?id=42'


@pytest.mark.parametrize('url', ['http://example.com/a', 'https://localhost/a', 'https://127.0.0.1/a', 'https://192.168.1.1/a', 'https://user@example.com/a', 'https://example.com:443/a', 'https://intranet.local/a', 'https://example.invalid/a'])
def test_public_url_rejects_unsafe_or_implausible_hosts(url):
    assert public_url(url) is None


@pytest.mark.parametrize('host', ['acme.com', 'careers.acme.com.br', 'careers.acme.co.uk'])
def test_verifies_employer_page_with_application_form(host):
    title = 'AI Research Engineer, Data Pipelines (Remote, Latin America) | Careers at Acme'
    text = '''# AI Research Engineer, Data Pipelines

## Acme is a research lab

We are growing our delivery team. As an engineer, you will build pipelines.

## Core responsibilities
- Build data pipelines and run experiments.
- Collaborate with research teams.

## Qualifications
- Experience with software engineering.

Type this number in the last question of the form.'''
    result = verify_page(f'https://{host}/open-roles/data', text, title)
    assert result['title'] == 'AI Research Engineer, Data Pipelines'
    assert result['company'] == 'Acme'
    assert verify_page('https://acme.com.br.other.com/jobs/1', text, title) is None
    assert 'Remote, Latin America' in result['location_evidence']
    assert result['application_url'] is None
    assert 'Build data pipelines' in result['description']


def test_preserves_application_link_and_rejects_closed_or_editorial():
    text = '''# Data Engineer
Company: Acme
Location: Remote, Brazil
## Responsibilities
- Build data pipelines.
[Apply now](https://careers.acme.com/apply?id=23&utm_source=web)'''
    result = verify_page('https://acme.com/jobs/23', text, 'Data Engineer | Acme')
    assert result['application_url'] == 'https://careers.acme.com/apply?id=23'
    assert verify_page('https://acme.com/jobs/23', text + '\nThis position is no longer accepting applications.', 'Data Engineer | Acme') is None
    assert verify_page('https://acme.com/blog/jobs', '# Top Data Engineer jobs\nRead our guide to finding roles. [Apply now](https://acme.com/apply)', 'Top jobs') is None


def test_page_closed_requires_explicit_closure():
    from rolewatch.web_postings import page_closed
    assert page_closed('This position is no longer accepting applications.')
    assert page_closed('This job has expired. Thank you for your interest.')
    assert not page_closed('Applications are closed only after we hire a candidate.')
    assert not page_closed('If this role is closed, see our other roles.')
    assert not page_closed('Apply before the application deadline. See other positions.')


def test_rejects_unknown_partner_employer_and_absent_application():
    text = '''# Forward Deployed Engineer (AI)
We're seeking a Senior Forward Deployed Engineer to join our partner AI companies.
## What You'll Do
- Build integrations with customer systems.
## Requirements
- Experience with engineering.'''
    assert verify_page('https://www.ruzora.com/jobs/forward-deployed-engineer', text, 'Forward Deployed Engineer (AI) | Ruzora') is None


def test_direct_employer_page_with_reversed_title_and_prose():
    text = '''# Senior Software Engineer, AI Engineer (Brazil)
Location

São Paulo, Brazil

Location type

Remote

TRM Labs provides intelligence solutions. We're looking for a senior engineer to build AI-powered products, tooling, and infrastructure for our analysts.

## Application Instructions
We encourage you to apply directly. Every application is reviewed by our Talent team.'''
    result = verify_page('https://www.trmlabs.com/careers/83ebea18', text, 'TRM Labs | Senior Software Engineer, AI Engineer (Brazil)')
    assert result['company'] == 'TRM Labs'
    assert 'São Paulo, Brazil' in result['location_evidence']


def test_public_url_preserves_ambiguous_identity_parameters():
    assert public_url('https://example.com/job?source=team&ref=123&gh_src=board') == 'https://example.com/job?source=team&ref=123'


def test_url_limit_applies_after_query_encoding():
    assert public_url('https://acme.com/jobs?id=' + 'é' * 400) is None
