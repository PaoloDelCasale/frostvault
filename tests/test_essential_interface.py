"""DB-free request-scope, deep-link and Owner shell contracts (#430)."""
from contextlib import contextmanager
import unittest
from unittest.mock import Mock, patch

from app.errors import NotFound
from app import main
from app.routes import deps
from app.services.file_listing import FileListing
from app.services import job_admission
from app.services.display_currency import DisplayCurrency
from app.services.notification_links import notification_path, notification_url
from app.services.operation_policies import OperationPolicy
from tests.fixtures import http_client


class EssentialInterfaceTests(unittest.TestCase):
    @contextmanager
    def connection(self, connection):
        yield connection

    def test_explicit_scope_ignores_session_selection_and_never_mutates_it(self):
        connection = Mock(); connection.execute.return_value.fetchone.return_value = {"id": 2, "name": "Second"}
        with patch.object(deps, "db", lambda: self.connection(connection)):
            vault = deps.vault_in_path(2, {"id": 1})
        self.assertEqual(vault["id"], 2)
        # One read of the Vault in the path: the Session is neither read nor written.
        self.assertEqual(connection.execute.call_count, 1)
        self.assertEqual(connection.execute.call_args.args[1], (2,))

    def test_explicit_invalid_or_stopped_scope_does_not_fall_back_to_another_vault(self):
        connection = Mock(); connection.execute.return_value.fetchone.return_value = None
        with patch.object(deps, "db", lambda: self.connection(connection)):
            with self.assertRaises(NotFound):
                deps.vault_in_path(99, {"id": 1})
        self.assertEqual(connection.execute.call_count, 1)

    def test_all_vault_scoped_contracts_accept_explicit_identity(self):
        paths = main.app.openapi()["paths"]
        for path in ["/api/vaults/{vault_id}/files", "/api/vaults/{vault_id}/files/detail", "/api/vaults/{vault_id}/stats", "/api/vaults/{vault_id}/files/versions", "/api/vaults/{vault_id}/recover", "/api/vaults/{vault_id}/free-space", "/api/vaults/{vault_id}/cloud-purge", "/api/vaults/{vault_id}/jobs/cancel", "/api/vaults/{vault_id}/operation-policy", "/api/vaults/{vault_id}/lifecycle", "/api/vaults/{vault_id}/move"]:
            for method, operation in paths[path].items():
                if method in {"get", "post", "put"}:
                    self.assertIn("vault_id", [p["name"] for p in operation.get("parameters", [])], (path, method))

    def test_new_global_endpoints_require_owner_and_retired_admin_apis_are_gone(self):
        client = http_client()
        for path in ["/api/files/search", "/api/vaults/1/files/detail?path=photo.jpg", "/api/general", "/api/problems"]:
            self.assertEqual(client.get(path).status_code, 401, path)
        for path in main.app.openapi()["paths"]:
            self.assertFalse(path.startswith("/api/admin/"), path)
        self.assertNotIn("/vault/access", main.app.openapi()["paths"])

    def test_deep_links_encode_vault_path_directory_and_hostile_characters(self):
        path = notification_path(2, {"path": "photos/a & #雪.jpg"})
        self.assertIn("vault_id=2", path)
        self.assertIn("directory=photos", path)
        self.assertIn("file=photos%2Fa", path)
        self.assertEqual(notification_url("https://example.test", 2, {"path": "photo.jpg"}), "https://example.test/?vault_id=2&directory=&file=photo.jpg")
        self.assertIsNone(notification_url("https://userinfo@example.com", 2, {}))
        self.assertIsNone(notification_url("javascript:alert(1)", 2, {}))
        self.assertEqual(notification_path(None, {}), "/general")

    def test_recursive_cold_recovery_estimate_has_numeric_time_and_no_version_picker(self):
        connection = Mock()
        connection.execute.return_value.fetchall.return_value = [
            {"storage_class": "DEEP_ARCHIVE", "bytes": 1024**3},
            {"storage_class": "STANDARD", "bytes": 12},
        ]
        with (patch.object(job_admission, "db", lambda: self.connection(connection)),
              patch.object(job_admission.display_currency, "load", return_value=DisplayCurrency())):
            preview = job_admission.estimate_recovery(2, path="photos", is_directory=True, restore_tier="Bulk")
        self.assertTrue(preview["requires_restore"])
        self.assertIsNone(preview["archive_version_id"])
        self.assertIsInstance(preview["estimate"]["estimated_hours"], (float, int))
        self.assertEqual(preview["estimate"]["tier"], "Bulk")
        self.assertEqual(connection.execute.call_args.args[1], [2, "photos/"])
        self.assertIn("starts_with(f.path, %s)", connection.execute.call_args.args[0])
        self.assertTrue(all(call.args[0].startswith("SELECT") for call in connection.execute.call_args_list))

    def test_live_stream_keeps_owner_revocation_gate(self):
        from app.services import catalog_event_stream as stream
        auth = {"revoked_at": None, "idle_expires_at": "2099-01-01T00:00:00+00:00",
                "absolute_expires_at": "2099-01-01T00:00:00+00:00", "session_session_version": 1,
                "owner_session_version": 1, "vault_available": 1}
        connection = Mock()
        connection.execute.return_value.fetchone.side_effect = [auth, {"revision": 0, "retained_from_revision": 1}]
        with patch.object(stream, "db", lambda: self.connection(connection)):
            tick = stream.stream_tick_snapshot(session_id="s", vault_id=2, after_revision=0)
        self.assertTrue(tick.ok)
        connection.execute.return_value.fetchone.side_effect = [{**auth, "revoked_at": "2026-01-01"}]
        with patch.object(stream, "db", lambda: self.connection(connection)):
            tick = stream.stream_tick_snapshot(session_id="s", vault_id=2, after_revision=0)
        self.assertEqual(tick.error, "session_revoked")

    def test_search_is_sql_paged_and_missing_volume_cannot_match_cloud_only(self):
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = {"total": 0}
        connection.execute.return_value.fetchall.return_value = []
        # The Vault's exclusion rules are part of the state SQL (#498); the policy
        # lookup is a separate read, so keep this test's call sequence about search.
        with patch("app.services.operation_policies.get_policy", return_value=OperationPolicy()):
            result = FileListing(connection).search_protected_vaults([
                {"id": 1, "name": "First", "unconfirmed": False},
                {"id": 2, "name": "Missing", "unconfirmed": True},
            ], search="photo", state="cloud_only", page=2, page_size=10)
        self.assertEqual(result["items"], [])
        calls = connection.execute.call_args_list
        self.assertIn("UNION ALL", calls[1].args[0])
        # The missing volume's Vault shows unconfirmed, so cloud_only cannot
        # match there; only Excluded and Unsupported keep their state (#711).
        self.assertIn("WHEN (TRUE) AND", calls[1].args[0])
        self.assertIn("LIMIT %s OFFSET %s", calls[1].args[0])
        self.assertEqual(calls[1].args[1][-2:], [10, 10])
        self.assertTrue(all("DELETE" not in call.args[0] and "UPDATE" not in call.args[0] for call in calls))
