"""The operator transport reads only pinned GitHub.com metadata, without network in CI."""

import io
import json
import ssl
from unittest import TestCase, mock

from mandor.sandbox_github import SandboxGitHub, SandboxGitHubError

SHA = "ab" * 20
TOKEN = "ghs_synthetic"
ROOT = "/repos/example/sandbox"
REPO = {"id": 7, "full_name": "Example/Sandbox"}
COMMIT = {"sha": SHA}


class _Response(io.BytesIO):
    def __init__(self, status, data, encoding="identity"):
        super().__init__(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.status = status
        self.encoding = encoding

    def getheader(self, key, default=None):
        return self.encoding if key == "Content-Encoding" else default


class SandboxGitHubTests(TestCase):
    def client(self, **kwargs):
        return SandboxGitHub("example", "sandbox", 7, SHA, **kwargs)

    def test_direct_https_and_fixed_routes(self):
        with (
            mock.patch.dict("os.environ", {
                "MANDOR_GITHUB_TOKEN": TOKEN, "HTTPS_PROXY": "https://not-used.invalid"
            }, clear=True),
            mock.patch("mandor.sandbox_github.http.client.HTTPSConnection") as connect,
        ):
            conn = connect.return_value
            conn.getresponse.side_effect = [
                _Response(200, REPO), _Response(200, COMMIT),
                _Response(200, {"id": 9}), _Response(200, {"total_count": 1, "jobs": [{}]}),
            ]
            client = self.client()
            client.verify_target()
            self.assertEqual(client.get_run(9)["id"], 9)
            self.assertEqual(client.get_jobs(9, 2)["total_count"], 1)
            self.assertEqual(conn.close.call_count, 4)
            self.assertEqual(len(connect.call_args_list), 4)
            for call in connect.call_args_list:
                self.assertEqual(call.args, ("api.github.com",))
                self.assertEqual(call.kwargs["timeout"], 8)
                self.assertEqual(call.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(call.kwargs["context"].check_hostname)
            self.assertEqual([call.args for call in conn.request.call_args_list], [
                ("GET", ROOT), ("GET", f"{ROOT}/git/commits/{SHA}"),
                ("GET", f"{ROOT}/actions/runs/9"),
                ("GET", f"{ROOT}/actions/runs/9/attempts/2/jobs?per_page=100"),
            ])
            for call in conn.request.call_args_list:
                self.assertEqual(call.kwargs["headers"]["Authorization"], f"Bearer {TOKEN}")

    def test_verification_clears_before_retry(self):
        transport = mock.Mock()
        transport.get.side_effect = [
            (200, json.dumps(REPO).encode()), (200, json.dumps(COMMIT).encode()),
            (200, b'{"id": 8, "full_name": "example/sandbox"}'),
        ]
        client = self.client(transport=transport, token=TOKEN)
        client.verify_target()
        with self.assertRaisesRegex(SandboxGitHubError, "repository_mismatch"):
            client.verify_target()
        with self.assertRaisesRegex(SandboxGitHubError, "unverified_run"):
            client.get_run(9)
        self.assertEqual(transport.get.call_count, 3)

    def test_no_token_fallback_and_no_read_before_verification(self):
        with (
            mock.patch.dict("os.environ", {"GH_TOKEN": TOKEN, "GITHUB_TOKEN": TOKEN}, clear=True),
            self.assertRaisesRegex(SandboxGitHubError, "invalid_installation_token"),
        ):
            self.client()
        transport = mock.Mock()
        client = self.client(token=TOKEN, transport=transport)
        for fun in [lambda: client.get_jobs(9, 1), lambda: client.get_run(9)]:
            with self.assertRaises(SandboxGitHubError):
                fun()
        transport.get.assert_not_called()

    def test_invalid_targets_rejected(self):
        for owner, repo, repo_id, sha in [
            ("https://invalid", "sandbox", 7, SHA), ("example", "..", 7, SHA),
            ("example", "a/b", 7, SHA), ("example", "a%2fb", 7, SHA),
            ("example", "safe", True, SHA), ("example", "safe", 0, SHA),
            ("example", "safe", 2**63, SHA), ("example", "safe", 7, "main"),
        ]:
            with self.assertRaisesRegex(SandboxGitHubError, "invalid_target"):
                SandboxGitHub(owner, repo, repo_id, sha, token=TOKEN)

    def test_drift_and_untrusted_payloads_fail_closed(self):
        mismatches = [
            ({"id": 7, "full_name": "foreign/sandbox"}, None, "repository_mismatch"),
            ({"id": 7.0, "full_name": "example/sandbox"}, None, "repository_mismatch"),
            (REPO, {"sha": "cd" * 20}, "commit_mismatch"),
        ]
        for repo, commit, code in mismatches:
            transport = mock.Mock()
            transport.get.side_effect = [(200, json.dumps(x).encode()) for x in (repo, commit)]
            client = self.client(transport=transport, token=TOKEN)
            with self.assertRaisesRegex(SandboxGitHubError, code):
                client.verify_target()
            with self.assertRaisesRegex(SandboxGitHubError, "unverified_run"):
                client.get_run(1)

    def test_response_bounds_and_redaction(self):
        cases = [(301, b"unused", "redirect_denied"), (403, b"unused", "access_denied"),
                 (429, b"", "rate_limited"), (404, b"", "not_found"),
                 (503, b"", "provider_error"), (200, b"[1]", "invalid_response"),
                 (200, b"\xff", "invalid_response"), (200, TOKEN.encode(), "invalid_response"),
                 (200, b"x" * 1_048_577, "response_too_large")]
        for status, payload, code in cases:
            with mock.patch("mandor.sandbox_github.http.client.HTTPSConnection") as connect:
                conn = connect.return_value
                conn.getresponse.return_value = _Response(status, payload)
                with self.assertRaises(SandboxGitHubError) as error:
                    self.client(token=TOKEN).verify_target()
                self.assertEqual(str(error.exception), code)
                self.assertEqual(conn.request.call_count, 1)
                conn.close.assert_called_once()
        transport = mock.Mock()
        transport.get.side_effect = OSError(TOKEN)
        with self.assertRaises(SandboxGitHubError) as error:
            self.client(token=TOKEN, transport=transport).verify_target()
        self.assertEqual(str(error.exception), "transport_error")

    def test_budget_and_complete_single_jobs_page(self):
        transport = mock.Mock()
        transport.get.side_effect = [
            (200, json.dumps(REPO).encode()), (200, json.dumps(COMMIT).encode()),
            (200, b'{"total_count": 2, "jobs": [{}]}'), *[(200, b"{}")] * 29,
        ]
        client = self.client(token=TOKEN, transport=transport)
        client.verify_target()
        for invalid in (True, 0, -1, "3", 2**63):
            with self.assertRaises(SandboxGitHubError):
                client.get_jobs(9, invalid)
            with self.assertRaises(SandboxGitHubError):
                client.get_run(invalid)
        with self.assertRaisesRegex(SandboxGitHubError, "incomplete_jobs"):
            client.get_jobs(9, 2)
        for _ in range(29):
            client.get_run(9)
        with self.assertRaisesRegex(SandboxGitHubError, "request_limit"):
            client.get_run(9)
        self.assertEqual(transport.get.call_count, 32)
