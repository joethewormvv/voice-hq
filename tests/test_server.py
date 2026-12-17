import json
import os
import unittest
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

    @patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False)
    @patch("server.urllib.request.urlopen", return_value=FakeResponse())
    def test_gemini_history_maps_assistant_turn_to_model_role(self, mocked_urlopen):
        history = [
            server.ChatTurn(role="user", content="Can I book an appointment?"),
            server.ChatTurn(role="assistant", content="Of course. What day works?"),
        ]

        reply, status = server.generate_reply(
            ("Example Salon", "Alex", "Thanks for calling!", "Be helpful."),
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
