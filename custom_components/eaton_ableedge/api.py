"""API client for the Eaton AbleEdge Breakers integration.

This module implements the API flow described in the project README using
Home Assistant's shared async HTTP client (aiohttp). No shell commands or
blocking I/O are used.
"""
from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import ClientError, ClientResponse, ClientSession

from .const import (
    BREAKER_COMMAND_URL,
    BREAKER_URL_TEMPLATE,
    DEFAULT_TOKEN_LIFETIME_SECONDS,
    OAUTH_TOKEN_URL,
    USER_LOGIN_URL,
    ORGANIZATION_TOKEN_URL,
    TOKEN_REFRESH_SAFETY_MARGIN_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


class EatonAbleEdgeApiError(Exception):
    """Base error for the Eaton AbleEdge API client."""


class EatonAbleEdgeAuthError(EatonAbleEdgeApiError):
    """Raised when authentication/authorization with Eaton fails.

    This covers an invalid API key/secret, an invalid/expired organization
    secret, or a 401/403 response from Eaton.
    """


class EatonAbleEdgeConnectionError(EatonAbleEdgeApiError):
    """Raised when there is a network/communication problem with Eaton."""


@dataclass
class _CachedToken:
    """An in-memory cached token with an expiry timestamp."""

    value: str | None = None
    expires_at: float = 0.0

    def is_valid(self) -> bool:
        """Return True if the token exists and is not near expiry."""
        return bool(self.value) and time.monotonic() < self.expires_at


@dataclass
class EatonAbleEdgeApiClient:
    """Client for interacting with the Eaton AbleEdge APIs.

    Tokens are cached in memory only for the lifetime of this object and are
    never persisted to disk, logs, or diagnostics.
    """

    session: ClientSession
    api_key: str
    api_secret: str
    client_id: str
    organization_secret: str
    # Used only to authorize the OAuth token before requesting the organization
    # token; never sent with any other request.
    account_username: str | None = None
    account_password: str | None = None

    _oauth_token: _CachedToken = field(default_factory=_CachedToken, init=False)
    _organization_token: str | None = field(default=None, init=False)

    def _basic_auth_value(self) -> str:
        """Build the Basic authorization value from the API key/secret.

        Equivalent to `echo -n "<API_KEY>:<API_SECRET>" | base64`, done
        directly in Python instead of shelling out.
        """
        raw = f"{self.api_key}:{self.api_secret}".encode("utf-8")
        return base64.b64encode(raw).decode("ascii")

    async def _request_json(
        self, method: str, url: str, *, endpoint: str, **kwargs: Any
    ) -> tuple[ClientResponse, Any]:
        """Make an HTTP request and return the response and parsed JSON body."""
        try:
            response = await self.session.request(method, url, **kwargs)
        except (ClientError, TimeoutError) as err:
            _LOGGER.warning(
                "Eaton API %s %s failed before receiving an HTTP response (%s)",
                method,
                endpoint,
                type(err).__name__,
            )
            raise EatonAbleEdgeConnectionError(
                f"Error communicating with Eaton API ({endpoint})"
            ) from err

        if response.status >= 400:
            _LOGGER.warning(
                "Eaton API %s %s failed (HTTP %s)",
                method,
                endpoint,
                response.status,
            )

        try:
            data = await response.json(content_type=None)
        except TimeoutError as err:
            _LOGGER.warning(
                "Eaton API %s %s response timed out (HTTP %s, TimeoutError)",
                method,
                endpoint,
                response.status,
            )
            raise EatonAbleEdgeConnectionError(
                f"Timed out reading Eaton API response ({endpoint})"
            ) from err
        except (ValueError, ClientError) as err:
            data = None
            if response.status < 400:
                _LOGGER.warning(
                    "Eaton API %s %s returned unreadable JSON (HTTP %s, %s)",
                    method,
                    endpoint,
                    response.status,
                    type(err).__name__,
                )
            if response.status in (401, 403):
                raise EatonAbleEdgeAuthError(
                    f"Eaton API authorization failed for {endpoint} "
                    f"(status {response.status})"
                ) from err
            if response.status >= 400:
                raise EatonAbleEdgeConnectionError(
                    f"Invalid response from Eaton API ({endpoint}): "
                    f"status {response.status}"
                ) from err

        if response.status in (401, 403):
            raise EatonAbleEdgeAuthError(
                f"Eaton API authorization failed for {endpoint} "
                f"(status {response.status})"
            )
        if response.status >= 400:
            raise EatonAbleEdgeConnectionError(
                f"Eaton API request to {endpoint} failed with status "
                f"{response.status}"
            )

        return response, data

    async def async_get_oauth_token(self, *, force_refresh: bool = False) -> str:
        """Return a valid OAuth token, refreshing it if needed.

        Refreshes proactively before expiry (with a safety margin) based on
        the `expires_in` value returned by Eaton, rather than a hard-coded
        interval.
        """
        if not force_refresh and self._oauth_token.is_valid():
            return self._oauth_token.value  # type: ignore[return-value]

        headers = {
            "Authorization": f"Basic {self._basic_auth_value()}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        params = {"grant_type": "client_credentials"}

        _, data = await self._request_json(
            "POST",
            OAUTH_TOKEN_URL,
            endpoint=OAUTH_TOKEN_URL,
            headers=headers,
            params=params,
            data="",
        )

        if not isinstance(data, dict) or "access_token" not in data:
            raise EatonAbleEdgeAuthError(
                "Eaton OAuth token response did not include an access_token"
            )

        access_token = data["access_token"]
        try:
            expires_in = int(data.get("expires_in", DEFAULT_TOKEN_LIFETIME_SECONDS))
        except (TypeError, ValueError):
            expires_in = DEFAULT_TOKEN_LIFETIME_SECONDS

        safety_margin = min(
            TOKEN_REFRESH_SAFETY_MARGIN_SECONDS, max(expires_in // 2, 0)
        )
        self._oauth_token = _CachedToken(
            value=access_token,
            expires_at=time.monotonic() + expires_in - safety_margin,
        )
        return access_token

    async def async_get_organization_token(
        self, *, force_refresh: bool = False
    ) -> str:
        """Retrieve and cache the AbleEdge organization token."""
        if not force_refresh and self._organization_token:
            return self._organization_token

        oauth_token = await self.async_get_oauth_token()
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + oauth_token,
        }
        if self.account_username and self.account_password:
            try:
                await self._request_json(
                    "POST",
                    USER_LOGIN_URL,
                    endpoint=USER_LOGIN_URL,
                    headers=headers,
                    json={
                        "email": self.account_username,
                        "password": self.account_password,
                    },
                )
            except EatonAbleEdgeApiError:
                # Already logged with its HTTP status; keep status reads working.
                _LOGGER.warning(
                    "Eaton account login failed; breaker commands may not work"
                )
        body = {
            "clientId": self.client_id,
            "secret": self.organization_secret,
        }

        _, data = await self._request_json(
            "POST",
            ORGANIZATION_TOKEN_URL,
            endpoint=ORGANIZATION_TOKEN_URL,
            headers=headers,
            json=body,
        )

        if not isinstance(data, dict) or "token" not in data:
            raise EatonAbleEdgeAuthError(
                "Eaton organization token response did not include a token"
            )

        self._organization_token = data["token"]
        return self._organization_token

    async def async_get_breaker_data(self, breaker_id: str) -> dict[str, Any]:
        """Fetch breaker data for the configured breaker ID."""
        return await self._async_get_breaker_data(breaker_id, retry_on_auth_error=True)

    async def _async_get_breaker_data(
        self, breaker_id: str, *, retry_on_auth_error: bool
    ) -> dict[str, Any]:
        """Fetch breaker data, optionally retrying once after a token refresh."""
        organization_token = await self.async_get_organization_token()
        headers = {
            "accept": "application/json",
            "api-key": self.api_key,
            "authorization": "Bearer " + organization_token,
        }
        url = BREAKER_URL_TEMPLATE.format(breaker_id=breaker_id)

        try:
            response, data = await self._request_json(
                "GET", url, endpoint=BREAKER_URL_TEMPLATE, headers=headers
            )
        except EatonAbleEdgeAuthError:
            if not retry_on_auth_error:
                raise
            # The organization token may have expired or been revoked;
            # force a refresh and retry once. If the underlying OAuth token
            # itself is invalid, this call will raise an auth error too.
            await self.async_get_organization_token(force_refresh=True)
            return await self._async_get_breaker_data(
                breaker_id, retry_on_auth_error=False
            )

        if not isinstance(data, dict):
            _LOGGER.warning(
                "Eaton API GET %s returned an unexpected JSON structure (HTTP %s)",
                BREAKER_URL_TEMPLATE,
                response.status,
            )
            raise EatonAbleEdgeConnectionError(
                "Unexpected breaker data response"
            )

        return data

    async def async_set_breaker_power(self, breaker_id: str, *, on: bool) -> None:
        """Request a remote contact position, retrying once on authorization failure."""
        await self._async_set_breaker_power(breaker_id, on=on, retry_on_auth_error=True)

    async def _async_set_breaker_power(
        self, breaker_id: str, *, on: bool, retry_on_auth_error: bool
    ) -> None:
        """Send an immediate command to the configured breaker."""
        organization_token = await self.async_get_organization_token()
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "api-key": self.api_key,
            "Authorization": "Bearer " + organization_token,
        }
        body = {
            "commands": [{
                "type": "SetRemoteHandlePosition",
                "params": {"remoteContactPosition": "Closed" if on else "Open"},
            }],
            "breakerIds": [breaker_id],
        }
        try:
            response, data = await self._request_json(
                "POST", BREAKER_COMMAND_URL, endpoint=BREAKER_COMMAND_URL,
                headers=headers, json=body,
            )
            _LOGGER.debug(
                "Eaton breaker command (on=%s) returned HTTP %s: %s",
                on,
                response.status,
                data,
            )
        except EatonAbleEdgeAuthError:
            if not retry_on_auth_error:
                raise
            await self.async_get_organization_token(force_refresh=True)
            await self._async_set_breaker_power(
                breaker_id, on=on, retry_on_auth_error=False
            )

    def get_cached_token_diagnostics(self) -> dict[str, str | None]:
        """Return the current in-memory token values, for diagnostics use only.

        These values are never persisted; callers are responsible for
        redacting them before including them in any diagnostics output.
        """
        return {
            "oauth_token": self._oauth_token.value,
            "organization_token": self._organization_token,
        }

    async def async_validate_credentials(self) -> None:
        """Validate credentials end-to-end (used by the config flow).

        Acquires an OAuth token and organization token. Raises
        EatonAbleEdgeAuthError or EatonAbleEdgeConnectionError on failure.
        """
        await self.async_get_oauth_token(force_refresh=True)
        await self.async_get_organization_token(force_refresh=True)
