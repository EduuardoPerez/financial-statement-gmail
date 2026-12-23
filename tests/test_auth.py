import json
from pathlib import Path

import pytest

from financial_statement_gmail.auth import SCOPE, AuthorizationError, authorize


class Credentials:
    scopes = [SCOPE]
    granted_scopes = [SCOPE]
    refresh_token = "synthetic-refresh"

    def __init__(self, valid=True):
        self.valid = valid

    def to_json(self):
        return json.dumps({"scopes": self.scopes, "token": "synthetic-token"})


class Backend:
    def __init__(self, credentials=None, failure=None):
        self.credentials = credentials or Credentials()
        self.failure = failure
        self.calls = []

    def load(self, info):
        self.calls.append("load")
        return self.credentials

    def consent(self, client):
        self.calls.append("consent")
        if self.failure:
            raise AuthorizationError(self.failure)
        return self.credentials

    def refresh(self, credentials):
        self.calls.append("refresh")
        if self.failure:
            raise AuthorizationError(self.failure)
        credentials.valid = True

    def smoke(self, credentials):
        self.calls.append("smoke")


def private_file(directory: Path, name: str, data: dict):
    directory.chmod(0o700)
    path = directory / name
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path


def test_disabled_no_backend_or_files(tmp_path):
    backend = Backend()
    assert (
        authorize(directory=tmp_path / "missing", backend=backend).status == "disabled"
    )
    assert not backend.calls


def test_missing_and_wrong_scope(tmp_path):
    tmp_path.chmod(0o700)
    backend = Backend()
    assert (
        authorize(enabled=True, directory=tmp_path, backend=backend).status
        == "missing_credentials"
    )
    private_file(
        tmp_path,
        "token.json",
        {"scopes": ["https://www.googleapis.com/auth/spreadsheets"]},
    )
    assert (
        authorize(enabled=True, directory=tmp_path, backend=backend).status
        == "scope_mismatch"
    )
    assert not backend.calls


@pytest.mark.parametrize("failure", [None, "revoked_or_expired", "refresh_failed"])
def test_refresh_and_failure(tmp_path, failure):
    path = private_file(tmp_path, "token.json", {"scopes": [SCOPE]})
    original = path.read_bytes()
    backend = Backend(Credentials(valid=False), failure)
    status = authorize(enabled=True, directory=tmp_path, backend=backend).status
    assert backend.calls == ["load", "refresh"]
    if failure:
        assert status == failure
        assert path.read_bytes() == original
    else:
        assert status == "authorized"
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("denied", [False, True])
def test_explicit_consent_and_smoke(tmp_path, denied):
    private_file(
        tmp_path,
        "credentials.json",
        {
            "installed": {
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        },
    )
    backend = Backend(failure="denied" if denied else None)
    status = authorize(
        enabled=True, consent=True, smoke=True, directory=tmp_path, backend=backend
    ).status
    assert status == ("denied" if denied else "authorized")
    assert backend.calls == (["consent"] if denied else ["consent", "smoke"])
    assert (tmp_path / "token.json").exists() is not denied


def test_insecure_token_rejected(tmp_path):
    path = private_file(tmp_path, "token.json", {"scopes": [SCOPE]})
    path.chmod(0o644)
    backend = Backend()
    assert (
        authorize(enabled=True, directory=tmp_path, backend=backend).status
        == "insecure_credentials"
    )
    assert not backend.calls


def test_granted_scope_mismatch_no_persistence(tmp_path):
    path = private_file(tmp_path, "token.json", {"scopes": [SCOPE]})
    before = path.read_bytes()
    credentials = Credentials()
    credentials.granted_scopes = []
    backend = Backend(credentials)
    outcome = authorize(enabled=True, directory=tmp_path, backend=backend)
    assert outcome.status == "scope_mismatch"
    assert path.read_bytes() == before


def test_expired_without_refresh_token(tmp_path):
    private_file(tmp_path, "token.json", {"scopes": [SCOPE]})
    credentials = Credentials(valid=False)
    credentials.refresh_token = None
    backend = Backend(credentials)
    assert (
        authorize(enabled=True, directory=tmp_path, backend=backend).status == "expired"
    )
    assert backend.calls == ["load"]
