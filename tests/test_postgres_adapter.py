import base64
import unittest
from unittest.mock import patch

from fastapi import HTTPException

import server


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row

    def fetchall(self):
        return [self.row] if self.row else []


class FakeConnection:
    def __init__(self):
        self.sql = None
        self.parameters = None
        self.committed = False
        self.closed = False

    def execute(self, sql, parameters=()):
        self.sql = sql
        self.parameters = parameters
        return FakeCursor({"id": 42, "name": "Voice HQ"})

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


class PostgresAdapterTests(unittest.TestCase):
    def test_question_mark_parameters_are_converted_for_postgres(self):
        raw = FakeConnection()
        conn = server.PostgresConnection(raw)
        row = conn.execute("SELECT id,name FROM users WHERE id=?", (42,)).fetchone()
        self.assertEqual(raw.sql, "SELECT id,name FROM users WHERE id=%s")
        self.assertEqual(raw.parameters, (42,))
        self.assertEqual(row["id"], 42)
        self.assertEqual(row[0], 42)
        self.assertEqual(row["name"], "Voice HQ")
        self.assertEqual(row[1], "Voice HQ")
        self.assertEqual(tuple(row), (42, "Voice HQ"))

    def test_fetchall_wraps_rows_with_sqlite_compatible_indexing(self):
        raw = FakeConnection()
        rows = server.PostgresConnection(raw).execute("SELECT id,name FROM users").fetchall()
        self.assertEqual(rows[0][0], 42)
        self.assertEqual(rows[0]["name"], "Voice HQ")

    def test_commit_and_close_are_forwarded(self):
        raw = FakeConnection()
        conn = server.PostgresConnection(raw)
        conn.commit()
        conn.close()
        self.assertTrue(raw.committed)
        self.assertTrue(raw.closed)


    def make_request(self, authorization=None):
        headers = []
        if authorization is not None:
            headers.append((b"authorization", authorization.encode("ascii")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/webhook",
            "raw_path": b"/webhook",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
        }
        return server.Request(scope)

    def test_bandwidth_webhook_requires_configured_basic_auth(self):
        with patch.dict("os.environ", {
            "BANDWIDTH_CALLBACK_USERNAME": "voicehq",
            "BANDWIDTH_CALLBACK_PASSWORD": "test-secret",
        }):
            token = base64.b64encode(b"voicehq:test-secret").decode("ascii")
            self.assertIsNone(server.require_bandwidth_webhook(self.make_request(f"Basic {token}")))

    def test_bandwidth_webhook_rejects_missing_or_invalid_credentials(self):
        with patch.dict("os.environ", {
            "BANDWIDTH_CALLBACK_USERNAME": "voicehq",
            "BANDWIDTH_CALLBACK_PASSWORD": "test-secret",
        }):
            with self.assertRaises(HTTPException) as missing:
                server.require_bandwidth_webhook(self.make_request())
            self.assertEqual(missing.exception.status_code, 401)
            bad = base64.b64encode(b"voicehq:wrong").decode("ascii")
            with self.assertRaises(HTTPException) as invalid:
                server.require_bandwidth_webhook(self.make_request(f"Basic {bad}"))
            self.assertEqual(invalid.exception.status_code, 401)

    def test_bandwidth_webhook_fails_closed_when_credentials_are_unset(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(HTTPException) as missing_config:
                server.require_bandwidth_webhook(self.make_request())
            self.assertEqual(missing_config.exception.status_code, 503)

if __name__ == "__main__":
    unittest.main()
