"""API diagnostics tests runnable without a Home Assistant installation."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from aiohttp import ClientConnectionError

# Load the standalone API without executing the Home Assistant entry point.
PACKAGE_NAME = "_eaton_ableedge_api_tests"
package = ModuleType(PACKAGE_NAME)
package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "custom_components/eaton_ableedge")
]
sys.modules[PACKAGE_NAME] = package
api = importlib.import_module(f"{PACKAGE_NAME}.api")


class ApiDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    """Verify failures are actionable without disclosing private data."""

    def setUp(self) -> None:
        self.response = SimpleNamespace(status=200, json=AsyncMock(return_value={}))
        self.session = SimpleNamespace(request=AsyncMock(return_value=self.response))
        self.client = api.EatonAbleEdgeApiClient(
            session=self.session,
            api_key="private-api-key",
            api_secret="private-api-secret",
            client_id="private-client-id",
            organization_secret="private-organization-secret",
        )
        self.client._oauth_token = api._CachedToken(
            value="private-oauth-token",
            expires_at=api.time.monotonic() + 60,
        )
        self.client._organization_token = "private-organization-token"
        self.logger = f"{PACKAGE_NAME}.api"

    def assert_private_data_absent(self, output: list[str]) -> None:
        self.assertNotIn("private-", "\n".join(output))

    async def test_http_failures_log_status_and_sanitized_endpoint(self) -> None:
        self.response.json.return_value = {"message": "private-response-body"}
        for status in (401, 403, 404, 429, 500):
            with self.subTest(status=status):
                self.response.status = status
                error = (
                    api.EatonAbleEdgeAuthError
                    if status in (401, 403)
                    else api.EatonAbleEdgeConnectionError
                )
                with self.assertLogs(self.logger, level="WARNING") as logs:
                    with self.assertRaises(error) as caught:
                        await self.client._async_get_breaker_data(
                            "private-breaker-id", retry_on_auth_error=False
                        )
                self.assertIn(f"HTTP {status}", logs.output[0])
                self.assertIn(api.BREAKER_URL_TEMPLATE, logs.output[0])
                self.assert_private_data_absent(logs.output)
                self.assertNotIn("private-", str(caught.exception))

    async def test_transport_errors_do_not_log_exception_text(self) -> None:
        for error in (
            ClientConnectionError("private-transport-details"),
            TimeoutError("private-timeout-details"),
        ):
            with self.subTest(error=type(error).__name__):
                self.session.request.side_effect = error
                with self.assertLogs(self.logger, level="WARNING") as logs:
                    with self.assertRaises(api.EatonAbleEdgeConnectionError):
                        await self.client.async_get_oauth_token(force_refresh=True)
                self.assertIn(api.OAUTH_TOKEN_URL, logs.output[0])
                self.assertIn(type(error).__name__, logs.output[0])
                self.assertIn("before receiving an HTTP response", logs.output[0])
                self.assert_private_data_absent(logs.output)

    async def test_invalid_json_does_not_log_response_or_exception_text(self) -> None:
        self.response.json.side_effect = ValueError("private-response-body")
        with self.assertLogs(self.logger, level="WARNING") as logs:
            with self.assertRaises(api.EatonAbleEdgeAuthError):
                await self.client.async_get_organization_token(force_refresh=True)
        self.assertIn("unreadable JSON (HTTP 200, ValueError)", logs.output[0])
        self.assertIn(api.ORGANIZATION_TOKEN_URL, logs.output[0])
        self.assert_private_data_absent(logs.output)

    async def test_non_json_http_error_keeps_http_error_classification(self) -> None:
        self.client._organization_token = None
        self.response.status = 403
        self.response.json.side_effect = ValueError("private-response-body")
        with self.assertLogs(self.logger, level="WARNING") as logs:
            with self.assertRaises(api.EatonAbleEdgeAuthError):
                await self.client.async_get_organization_token()
        self.assertEqual(len(logs.output), 1)
        self.assertIn(api.ORGANIZATION_TOKEN_URL, logs.output[0])
        self.assertIn("HTTP 403", logs.output[0])
        self.assert_private_data_absent(logs.output)

    async def test_success_preserves_data_without_warning(self) -> None:
        expected = {"status": {"loadStatus": {"val": True}}}
        self.response.json.return_value = expected
        with self.assertNoLogs(self.logger, level="WARNING"):
            actual = await self.client.async_get_breaker_data("private-breaker-id")
        self.assertEqual(actual, expected)

    async def test_body_timeout_logs_status_and_remains_connection_error(self) -> None:
        self.response.json.side_effect = TimeoutError("private-timeout-details")
        with self.assertLogs(self.logger, level="WARNING") as logs:
            with self.assertRaises(api.EatonAbleEdgeConnectionError):
                await self.client.async_get_breaker_data("private-breaker-id")
        self.assertIn("response timed out (HTTP 200, TimeoutError)", logs.output[0])
        self.assert_private_data_absent(logs.output)

    async def test_unexpected_breaker_shape_logs_sanitized_endpoint(self) -> None:
        self.response.json.return_value = ["private-response-body"]
        with self.assertLogs(self.logger, level="WARNING") as logs:
            with self.assertRaises(api.EatonAbleEdgeConnectionError):
                await self.client.async_get_breaker_data("private-breaker-id")
        self.assertIn(api.BREAKER_URL_TEMPLATE, logs.output[0])
        self.assertIn("unexpected JSON structure (HTTP 200)", logs.output[0])
        self.assert_private_data_absent(logs.output)

    async def test_validation_and_breaker_fetch_do_not_require_user_login(self) -> None:
        oauth_response = SimpleNamespace(
            status=200, json=AsyncMock(return_value={"access_token": "oauth"})
        )
        organization_response = SimpleNamespace(
            status=200, json=AsyncMock(return_value={"token": "organization"})
        )
        breaker_data = {"id": "breaker"}
        breaker_response = SimpleNamespace(
            status=200, json=AsyncMock(return_value=breaker_data)
        )
        self.session.request.side_effect = [
            oauth_response,
            organization_response,
            breaker_response,
        ]

        await self.client.async_validate_credentials()
        self.assertEqual(
            await self.client.async_get_breaker_data("breaker"), breaker_data
        )
        calls = self.session.request.call_args_list
        self.assertEqual(
            [(call.args[0], call.args[1]) for call in calls],
            [
                ("POST", api.OAUTH_TOKEN_URL),
                ("POST", api.ORGANIZATION_TOKEN_URL),
                ("GET", api.BREAKER_URL_TEMPLATE.format(breaker_id="breaker")),
            ],
        )
        self.assertEqual(
            calls[1].kwargs["json"],
            {
                "clientId": "private-client-id",
                "secret": "private-organization-secret",
            },
        )
        self.assertEqual(
            calls[2].kwargs["headers"]["authorization"], "Bearer organization"
        )

    async def test_account_login_authorizes_oauth_token_before_organization_token(self) -> None:
        self.client.account_username = "user@example.com"
        self.client.account_password = "private-password"
        self.session.request.side_effect = [
            SimpleNamespace(status=200, json=AsyncMock(return_value={})),
            SimpleNamespace(status=200, json=AsyncMock(return_value={"token": "org"})),
        ]

        await self.client.async_get_organization_token(force_refresh=True)

        calls = self.session.request.call_args_list
        self.assertEqual(
            [(c.args[0], c.args[1]) for c in calls],
            [("POST", api.USER_LOGIN_URL), ("POST", api.ORGANIZATION_TOKEN_URL)],
        )
        self.assertEqual(
            calls[0].kwargs["json"],
            {"email": "user@example.com", "password": "private-password"},
        )
        self.assertEqual(
            calls[0].kwargs["headers"]["Authorization"], "Bearer private-oauth-token"
        )

    async def test_failed_account_login_does_not_block_organization_token(self) -> None:
        self.client.account_username = "user@example.com"
        self.client.account_password = "private-password"
        self.session.request.side_effect = [
            SimpleNamespace(status=401, json=AsyncMock(return_value={})),
            SimpleNamespace(status=200, json=AsyncMock(return_value={"token": "org"})),
        ]
        with self.assertLogs(api.__name__, "WARNING") as logs:
            token = await self.client.async_get_organization_token(force_refresh=True)
        self.assertEqual(token, "org")
        self.assert_private_data_absent(logs.output)

    async def test_breaker_commands_use_expected_endpoint_and_payload(self) -> None:
        for on, position in ((True, "Closed"), (False, "Open")):
            with self.subTest(on=on):
                await self.client.async_set_breaker_power("breaker", on=on)
                call = self.session.request.call_args
                self.assertEqual(call.args, ("POST", api.BREAKER_COMMAND_URL))
                self.assertEqual(
                    call.kwargs["headers"],
                    {
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "api-key": "private-api-key",
                        "Authorization": "Bearer private-organization-token",
                    },
                )
                self.assertEqual(
                    call.kwargs["json"],
                    {
                        "commands": [{
                            "type": "SetRemoteHandlePosition",
                            "params": {"remoteContactPosition": position},
                        }],
                        "breakerIds": ["breaker"],
                    },
                )

    async def test_breaker_command_refreshes_expired_organization_token_once(self) -> None:
        denied = SimpleNamespace(status=401, json=AsyncMock(return_value={}))
        organization = SimpleNamespace(
            status=200, json=AsyncMock(return_value={"token": "new-token"})
        )
        self.session.request.side_effect = [denied, organization, self.response]
        with self.assertLogs(self.logger, level="WARNING"):
            await self.client.async_set_breaker_power("breaker", on=True)
        calls = self.session.request.call_args_list
        self.assertEqual([call.args[1] for call in calls], [
            api.BREAKER_COMMAND_URL, api.ORGANIZATION_TOKEN_URL, api.BREAKER_COMMAND_URL
        ])
        self.assertEqual(calls[2].kwargs["headers"]["Authorization"], "Bearer new-token")
        self.assertEqual(calls[0].kwargs["json"], calls[2].kwargs["json"])

    async def test_breaker_command_does_not_retry_connection_error(self) -> None:
        self.session.request.side_effect = TimeoutError()
        with self.assertLogs(self.logger, level="WARNING"):
            with self.assertRaises(api.EatonAbleEdgeConnectionError):
                await self.client.async_set_breaker_power("breaker", on=False)
        self.assertEqual(self.session.request.await_count, 1)
