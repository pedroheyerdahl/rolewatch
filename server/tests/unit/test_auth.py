from datetime import timedelta

import pytest
from fastapi import HTTPException

from rolewatch.auth import _resolve_token


@pytest.mark.parametrize('claims', [
    {'client_id': 'client_other', 'aud': 'rolewatch-api'},
    {'client_id': None},
    {'iss': 'https://other.example'},
    {'wrong_signature': True},
    {'sub_type': 'agent'},
    {'expires_in': timedelta(minutes=-2)},
], ids=['wrong-client', 'no-client', 'wrong-issuer', 'wrong-signature', 'agent', 'expired'])
def test_invalid_auth_token_is_rejected_before_database_access(token, claims):
    with pytest.raises(HTTPException) as error:
        _resolve_token(token(**claims)['Authorization'])
    assert error.value.status_code == 401
