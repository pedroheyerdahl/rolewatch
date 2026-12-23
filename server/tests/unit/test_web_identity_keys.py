import pytest

from rolewatch.job_store import identity_keys


def test_uuid_identity_requires_same_employer_and_title():
    uid = '990a102e-3596-49ac-b527-9addc25771c4'
    direct = {'company': 'TRM Labs', 'title': 'Data Engineer', 'url': f'https://trmlabs.com/careers/{uid}'}
    ats = {**direct, 'url': f'https://jobs.ashbyhq.com/trm-labs/{uid}/application'}
    assert set(identity_keys(direct)) & set(identity_keys(ats))
    assert not set(identity_keys(direct)) & set(identity_keys({**ats, 'title': 'Engineer'}))
    assert not set(identity_keys(direct)) & set(identity_keys({**ats, 'company': 'Other'}))
    assert not set(identity_keys(direct)) & set(identity_keys({**ats, 'url': 'https://else.com/jobs/123'}))


@pytest.mark.parametrize("prefix", ["web:", "jobtech:jobstream.api.jobtechdev.se:stream:"])
@pytest.mark.parametrize("form", ["https://acme.com/apply", "https://apply.workable.com/acme"])
def test_shared_form_does_not_merge_distinct_web_or_feed_openings(form, prefix):
    first = {'key': f'{prefix}1', 'company': 'Acme', 'title': 'Data Engineer',
             'url': 'https://acme.com/jobs/1', 'application_url': form}
    second = {**first, 'key': f'{prefix}2', 'url': 'https://acme.com/jobs/2'}
    assert set(identity_keys(first)).isdisjoint(identity_keys(second))
    ats = 'https://jobs.lever.co/acme/exact'
    # A feed ad's link joins the employer posting only through the index's publisher lookup, never as an alias.
    assert bool(set(identity_keys({**first, 'application_url': ats})) & set(identity_keys({'url': ats}))) is (
        prefix == "web:")
