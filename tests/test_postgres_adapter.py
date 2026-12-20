import unittest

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


if __name__ == "__main__":
    unittest.main()
