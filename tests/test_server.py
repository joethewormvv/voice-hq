import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException, Request
from unittest.mock import patch

import server
import public_widget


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
    def test_widget_key_returns_direct_customer_link_and_embed_code(self):
        request = Request({
            "type": "http", "method": "GET", "scheme": "https",
            "server": ("voice-hq.example", 443), "path": "/api/widget/key",
            "headers": [(b"host", b"voice-hq.example")], "query_string": b""
        })
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(public_widget, "db", server.db):
                    with patch.object(public_widget, "session_user", return_value=7):
                        result = public_widget.widget_key(request)
        self.assertTrue(result["url"].startswith("https://voice-hq.example/widget/"))
        self.assertIn(result["widget_id"], result["url"])
        self.assertIn("static/widget.js", result["script"])

    def test_public_receptionist_page_is_mobile_ready_and_rejects_unknown_key(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(public_widget, "db", server.db):
                    conn = server.db()
                    conn.execute("CREATE TABLE IF NOT EXISTS widget_keys (user_id INTEGER PRIMARY KEY, widget_id TEXT UNIQUE NOT NULL)")
                    conn.execute("INSERT INTO widget_keys(user_id,widget_id) VALUES (?,?)", (7, "valid-public-token"))
                    conn.commit()
                    conn.close()
                    page = public_widget.widget_frame("valid-public-token")
                    self.assertIn("viewport-fit=cover", page.body.decode())
                    self.assertIn("aria-live", page.body.decode())
                    self.assertIn("SpeechRecognition", page.body.decode())
                    with self.assertRaises(HTTPException) as error:
                        public_widget.widget_frame("unknown-token")
                    self.assertEqual(error.exception.status_code, 404)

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

    def test_business_voice_personality_is_saved_and_loaded(self):
        request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""})
        style = "Calm, upbeat, friendly West Coast receptionist with a relaxed pace."
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                conn = server.db()
                conn.execute("INSERT INTO users(email,password_hash) VALUES (?,?)", ("voice@example.com", "hash"))
                conn.execute("INSERT INTO agents(user_id,voice,voice_style) VALUES (?,?,?)", (1, "Aoede", style))
                conn.commit()
                conn.close()
                with patch.object(server, "session_user", return_value=1):
                    loaded = server.get_agent(request)
                    self.assertEqual(loaded["voice_style"], style)
                    self.assertEqual(loaded["voice"], "Aoede")

    @patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False)
    def test_speak_uses_documented_gemini_tts_interactions_api(self):
        class TTSResponse(FakeResponse):
            def read(self):
                return json.dumps({
                    "steps": [{
                        "type": "model_output",
                        "content": [{
                            "type": "audio",
                            "mime_type": "audio/wav",
                            "data": "ZmFrZS13YXY="
                        }]
                    }]
                }).encode()

        request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=11):
                    with patch("server.urllib.request.urlopen", return_value=TTSResponse()) as mocked:
                        result = server.speak(server.Speech(text="Thanks for calling. How can I help?"), request)

        self.assertEqual(result["audio"], "ZmFrZS13YXY=")
        self.assertEqual(result["mime_type"], "audio/wav")
        self.assertEqual(result["voice"], "Kore")
        outgoing = mocked.call_args.args[0]
        self.assertEqual(outgoing.full_url, "https://generativelanguage.googleapis.com/v1beta/interactions")
        self.assertEqual(outgoing.get_header("X-goog-api-key"), "test-key")
        payload = json.loads(outgoing.data.decode())
        self.assertEqual(payload["model"], "gemini-3.8-flash-tts")
        self.assertEqual(payload["response_format"], {"type": "audio"})
        self.assertEqual(payload["generation_config"]["speech_config"], [{"voice": "Kore"}])
        spoken = payload["input"][0]["content"][0]
        self.assertEqual(spoken["text"], "Thanks for calling. How can I help?")
        self.assertEqual(spoken["annotations"][0]["type"], "speech_metadata")
        self.assertIn("natural", spoken["annotations"][0]["style"])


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



    def test_health_reports_database_writability_and_storage_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                result = server.health()
        self.assertTrue(result["ok"])
        self.assertTrue(result["storage_writable"])
        self.assertEqual(result["storage_mode"], "local_filesystem")


    def test_health_reports_bandwidth_inbound_and_sms_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.dict(os.environ, {
                    "BANDWIDTH_ACCOUNT_ID": "test-account",
                    "BANDWIDTH_APPLICATION_ID": "test-application",
                    "BANDWIDTH_CLIENT_ID": "test-client",
                    "BANDWIDTH_CLIENT_SECRET": "test-secret",
                    "BANDWIDTH_MESSAGING_APPLICATION_ID": "test-messaging-app",
                }, clear=True):
                    result = server.health()
        self.assertEqual(result["phone_calls_provider"], "bandwidth")
        self.assertTrue(result["phone_inbound_configured"])
        self.assertTrue(result["sms_outbound_configured"])
        self.assertFalse(result["outbound_voice_calls_enabled"])

    def test_health_does_not_claim_phone_service_without_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.dict(os.environ, {}, clear=True):
                    result = server.health()
        self.assertIsNone(result["phone_calls_provider"])
        self.assertFalse(result["phone_calls_configured"])
        self.assertFalse(result["phone_inbound_configured"])
        self.assertFalse(result["sms_outbound_configured"])
        self.assertFalse(result["outbound_voice_calls_enabled"])

    def test_plivo_phone_xml_collects_speech_and_returns_to_voice_hq(self):
        with patch.dict(os.environ, {"APP_BASE_URL": "https://voice-hq-1.onrender.com"}, clear=False):
            response = server.phone_prompt_xml(7, "call-123", "Thanks for calling.")
        self.assertIn("application/xml", response.media_type)
        self.assertIn("inputType=\"speech\"", response.body.decode())
        self.assertIn("speechModel=\"phone_call\"", response.body.decode())
        self.assertIn("https://voice-hq-1.onrender.com/api/phone/input?user_id=7&amp;call_uuid=call-123", response.body.decode())
        self.assertIn("Thanks for calling.", response.body.decode())

    def test_phone_status_does_not_name_a_provider_without_credentials(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=1):
                    with patch.dict(os.environ, {}, clear=True):
                        result = server.phone_status(request)
        self.assertIsNone(result["provider"])
        self.assertFalse(result["configured"])
        self.assertIsNone(result["inbound_webhook"])
        self.assertFalse(result["sms_outbound_configured"])
        self.assertFalse(result["outbound_calls_enabled"])
        self.assertEqual(result["phone_number"], "")

    def test_phone_status_reports_bandwidth_inbound_and_sms_separately(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=1):
                    with patch.dict(os.environ, {
                        "APP_BASE_URL": "https://voice-hq-1.onrender.com",
                        "BANDWIDTH_ACCOUNT_ID": "test-account",
                        "BANDWIDTH_APPLICATION_ID": "test-application",
                        "BANDWIDTH_CLIENT_ID": "test-client",
                        "BANDWIDTH_CLIENT_SECRET": "test-secret",
                        "BANDWIDTH_MESSAGING_APPLICATION_ID": "test-messaging-app",
                    }, clear=True):
                        result = server.phone_status(request)
        self.assertEqual(result["provider"], "bandwidth")
        self.assertTrue(result["configured"])
        self.assertEqual(result["inbound_webhook"], "https://voice-hq-1.onrender.com/api/bandwidth/voice/initiate")
        self.assertTrue(result["sms_outbound_configured"])
        self.assertFalse(result["outbound_calls_enabled"])


    def test_sms_status_does_not_name_a_provider_without_credentials(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=1):
                    with patch.dict(os.environ, {}, clear=True):
                        result = server.sms_status(request)
        self.assertIsNone(result["provider"])
        self.assertFalse(result["configured"])
        self.assertEqual(result["from_number"], "")
        self.assertEqual(result["note"], "No SMS provider is configured.")

    def test_sms_status_reports_telnyx_only_when_credentials_and_number_exist(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=1):
                    with patch.dict(os.environ, {
                        "TELNYX_API_KEY": "test-key",
                        "TELNYX_FROM_NUMBER": "+12135551234"
                    }, clear=True):
                        result = server.sms_status(request)
        self.assertEqual(result["provider"], "telnyx")
        self.assertTrue(result["configured"])
        self.assertEqual(result["from_number"], "+12135551234")

    def test_sms_status_reports_bandwidth_and_requires_a_sending_number(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, "DB", Path(directory) / "voice_hq_test.db"):
                with patch.object(server, "session_user", return_value=1):
                    with patch.dict(os.environ, {
                        "BANDWIDTH_ACCOUNT_ID": "test-account",
                        "BANDWIDTH_CLIENT_ID": "test-client",
                        "BANDWIDTH_CLIENT_SECRET": "test-secret",
                        "BANDWIDTH_MESSAGING_APPLICATION_ID": "test-app"
                    }, clear=True):
                        result = server.sms_status(request)
        self.assertEqual(result["provider"], "bandwidth")
        self.assertFalse(result["configured"])
        self.assertEqual(result["from_number"], "")
        self.assertIn("no sending number", result["note"])

    def test_plivo_signature_validation_accepts_signed_webhook(self):
        import base64
        import hashlib
        import hmac
        nonce = "unit-test-nonce"
        url = "https://voice-hq-1.onrender.com/api/phone/inbound?source=test"
        body = b"To=%2B12135551234&CallUUID=call-123"
        params = [("To", "+12135551234"), ("CallUUID", "call-123")]
        signed = url + "." + "".join(key + value for key, value in sorted(params, key=lambda pair: pair[0])) + "." + nonce
        signature = base64.b64encode(hmac.new(b"test-token", signed.encode(), hashlib.sha256).digest()).decode()
        request = Request({
            "type": "http", "method": "POST", "scheme": "https",
            "server": ("voice-hq-1.onrender.com", 443),
            "path": "/api/phone/inbound", "raw_path": b"/api/phone/inbound",
            "query_string": b"source=test",
            "headers": [
                (b"host", b"voice-hq-1.onrender.com"),
                (b"x-plivo-signature-v3-nonce", nonce.encode()),
                (b"x-plivo-signature-v3", signature.encode())
            ]
        })
        with patch.dict(os.environ, {"PLIVO_AUTH_TOKEN": "test-token"}, clear=False):
            self.assertTrue(server.plivo_signature_valid(request, body))

    def test_plivo_signature_validation_rejects_unsigned_webhook(self):
        request = Request({
            "type": "http", "method": "POST", "scheme": "https",
            "server": ("voice-hq-1.onrender.com", 443),
            "path": "/api/phone/inbound", "raw_path": b"/api/phone/inbound",
            "query_string": b"",
            "headers": [(b"host", b"voice-hq-1.onrender.com")]
        })
        with patch.dict(os.environ, {"PLIVO_AUTH_TOKEN": "test-token"}, clear=False):
            self.assertFalse(server.plivo_signature_valid(request, b"To=%2B12135551234"))


    def test_pwa_manifest_is_valid_and_has_install_metadata(self):
        manifest_path = Path(server.BASE) / "static" / "manifest.webmanifest"
        icon_path = Path(server.BASE) / "static" / "icon.svg"
        manifest = json.loads(manifest_path.read_text())
        self.assertEqual(manifest["name"], "Voice HQ")
        self.assertEqual(manifest["display"], "standalone")
        self.assertTrue(icon_path.exists())
        self.assertEqual(manifest["icons"][0]["src"], "/static/icon.svg")

    def test_service_worker_is_served_with_root_scope_permission(self):
        response = server.service_worker()
        self.assertEqual(response.headers.get("service-worker-allowed"), "/")
        self.assertEqual(response.media_type, "application/javascript")



if __name__ == "__main__":
    unittest.main()
