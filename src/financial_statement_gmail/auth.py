"""Explicit, isolated Gmail OAuth authorization; no message access here."""

import contextlib
import json
import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class AuthorizationError(Exception):
    """A sanitized authorization outcome."""


class Backend(Protocol):
    def load(self, info: dict[str, Any]) -> Any: ...
    def consent(self, client: dict[str, Any]) -> Any: ...
    def refresh(self, credentials: Any) -> None: ...
    def smoke(self, credentials: Any) -> None: ...


@dataclass(frozen=True)
class Authorization:
    status: str
    credentials: Any = field(default=None, repr=False)


class GoogleBackend:
    def load(self, info: dict[str, Any]) -> Any:
        from google.oauth2.credentials import Credentials

        return Credentials.from_authorized_user_info(info)

    def consent(self, client: dict[str, Any]) -> Any:
        from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore[import-untyped]
        from oauthlib.oauth2 import OAuth2Error  # type: ignore[import-untyped]
        from requests.exceptions import RequestException

        flow = InstalledAppFlow.from_client_config(client, [SCOPE])
        try:
            # Do not print the authorization URL or request parameters.
            with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet):
                return flow.run_local_server(
                    host="127.0.0.1",
                    port=0,
                    authorization_prompt_message="",
                    success_message="Authorization complete. Return to the terminal.",
                    open_browser=True,
                )
        except OAuth2Error:
            raise AuthorizationError("denied") from None
        except RequestException:
            raise AuthorizationError("unavailable") from None

    def refresh(self, credentials: Any) -> None:
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import Request

        try:
            credentials.refresh(Request())
        except RefreshError as exc:
            details = exc.args[1] if len(exc.args) > 1 else {}
            status = (
                "revoked_or_expired"
                if isinstance(details, dict) and details.get("error") == "invalid_grant"
                else "refresh_failed"
            )
            raise AuthorizationError(status) from None
        except TransportError:
            raise AuthorizationError("unavailable") from None

    def smoke(self, credentials: Any) -> None:
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import AuthorizedSession
        from requests.exceptions import RequestException

        with AuthorizedSession(credentials) as session:
            try:
                response = session.get(
                    "https://gmail.googleapis.com/gmail/v1/users/me/profile", timeout=15
                )
            except RefreshError:
                raise AuthorizationError("revoked_or_expired") from None
            except RequestException, TransportError:
                raise AuthorizationError("unavailable") from None
        if response.status_code == 401:
            raise AuthorizationError("revoked_or_expired")
        if response.status_code == 403:
            raise AuthorizationError("denied")
        if response.status_code != 200:
            raise AuthorizationError("unavailable")


def private_directory() -> Path:
    return Path.home() / ".config" / "financial-statement-gmail"


def _private_json(path: Path) -> dict[str, Any]:
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "r") as stream:
        metadata = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            raise AuthorizationError("insecure_credentials")
        value = json.load(stream)
    if not isinstance(value, dict):
        raise AuthorizationError("invalid_credentials")
    return value


def _save(path: Path, credentials: Any) -> None:
    info = json.loads(credentials.to_json())
    if set(info.get("scopes") or []) != {SCOPE}:
        raise AuthorizationError("scope_mismatch")
    info["scopes"] = [SCOPE]
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(info, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def authorize(
    *,
    enabled: bool = False,
    consent: bool = False,
    smoke: bool = False,
    directory: Path | None = None,
    backend: Backend | None = None,
) -> Authorization:
    if not enabled:
        return Authorization("disabled")
    directory = directory or private_directory()
    backend = backend or GoogleBackend()
    token = directory / "token.json"
    try:
        metadata = directory.lstat()
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            return Authorization("insecure_credentials")
        if consent:
            client = _private_json(directory / "credentials.json")
            if set(client) != {"installed"} or not isinstance(
                client["installed"], dict
            ):
                return Authorization("invalid_credentials")
            installed = client["installed"]
            if (
                installed.get("auth_uri") != "https://accounts.google.com/o/oauth2/auth"
                or installed.get("token_uri") != "https://oauth2.googleapis.com/token"
            ):
                return Authorization("invalid_credentials")
            credentials = backend.consent(client)
        else:
            info = _private_json(token)
            if set(info.get("scopes") or []) != {SCOPE}:
                return Authorization("scope_mismatch")
            credentials = backend.load(info)
        if set(
            credentials.granted_scopes
            if credentials.granted_scopes is not None
            else credentials.scopes or []
        ) != {SCOPE}:
            return Authorization("scope_mismatch")
        if not credentials.valid:
            if not credentials.refresh_token:
                return Authorization("expired")
            backend.refresh(credentials)
            if not credentials.valid:
                return Authorization("expired")
        if set(
            credentials.granted_scopes
            if credentials.granted_scopes is not None
            else credentials.scopes or []
        ) != {SCOPE}:
            return Authorization("scope_mismatch")
        if smoke:
            backend.smoke(credentials)
        _save(token, credentials)
        return Authorization("authorized", credentials)
    except FileNotFoundError:
        return Authorization("missing_credentials")
    except AuthorizationError as exc:
        return Authorization(str(exc))
    except ValueError, OSError, KeyError, TypeError:
        return Authorization("invalid_credentials")
    except ImportError:
        return Authorization("provider_uninstalled")
