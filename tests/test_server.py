import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException, Request
from unittest.mock import patch

import server


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({
            "candidates": [{
                "content": {"parts": [{"text": "Sure, tomorrow afternoon works."}]}
            }]
        }).encode()


class VoiceHQTests(unittest.TestCase):
    def test_password_hash_uses_salt_and_verifies(self):
        first = server.password_hash("a-strong-test-password")
        second = server.password_hash("a-strong-test-password")
        self.assertNotEqual(first, second)
        self.assertTrue(server.verify_password("a-strong-test-password", first))
        self.assertFalse(server.verify_password("wrong-password", first))

    def test_leads_are_saved_and_isolated_by_business(self):
        request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=11):
                    saved = server.create_lead(
                        server.Lead(name="Taylor", phone="555-123-4567", request="Needs a roof repair quote"),
                        request,
                    )
                    self.assertTrue(saved["saved"])
                    self.assertEqual(len(server.list_leads(request)), 1)
                with patch.object(server, "session_user", return_value=22):
                    self.assertEqual(server.list_leads(request), [])

    def test_lead_requires_a_follow_up_contact(self):
        request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=11):
                    with self.assertRaises(HTTPException) as raised:
                        server.create_lead(server.Lead(name="Taylor", request="Needs a quote"), request)
                    self.assertEqual(raised.exception.status_code, 400)

    @patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False)
    @patch("server.urllib.request.urlopen", return_value=FakeResponse())
    def test_gemini_history_maps_assistant_turn_to_model_role(self, mocked_urlopen):
        history = [
            server.ChatTurn(role="user", content="Can I book an appointment?"),
            server.ChatTurn(role="assistant", content="Of course. What day works?"),
        ]

        reply, status = server.generate_reply(
            ("Example Salon", "Alex", "Thanks for calling!", "Be helpful.", "Salon", "", "", "", "", "", ""),
            "Tomorrow afternoon.",
            "inbound",
            history,
        )

        self.assertEqual(status, "connected")
        self.assertEqual(reply, "Sure, tomorrow afternoon works.")
        request = mocked_urlopen.call_args.args[0]
        payload = json.loads(request.data.decode())
        roles = [turn["role"] for turn in payload["contents"]]
        self.assertEqual(roles, ["user", "model", "user"])


if __name__ == "__main__":
    unittest.main()
