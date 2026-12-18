import base64
import json
import os
import tempfile
import unittest
import wave
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import server


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


class SpeechEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = server.DB
        server.DB = Path(self.temp_dir.name) / "test.db"
        conn = server.db()
        conn.execute(
            "INSERT INTO users (email,password_hash) VALUES (?,?)",
            ("test@example.com", "not-used")
        )
        conn.execute(
            "INSERT INTO agents (user_id,voice) VALUES (?,?)",
            (1, "Kore")
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        server.DB = self.original_db
        self.temp_dir.cleanup()

    def test_gemini_audio_is_requested_with_prebuilt_voice_and_wrapped_as_wav(self):
        pcm = bytes([0, 0]) * 2400
        wav_buffer = BytesIO()
        with wave.open(wav_buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(24000)
            wav_file.writeframes(pcm)
        provider_payload = {
            "steps": [{
                "type": "model_output",
                "content": [{
                    "type": "audio",
                    "data": base64.b64encode(wav_buffer.getvalue()).decode("ascii")
                }]
            }]
        }
        captured = {}

        def fake_urlopen(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse(json.dumps(provider_payload).encode())

        with patch.object(server, "session_user", return_value=1):
            with patch.dict(os.environ, {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_TTS_MODEL": "gemini-3.8-flash-lite-tts"
            }):
                with patch.object(server.urllib.request, "urlopen", side_effect=fake_urlopen):
                    result = server.speak(server.Speech(text="Hello there."), Mock())

        request_body = json.loads(captured["request"].data.decode())
        self.assertEqual(captured["request"].full_url, "https://generativelanguage.googleapis.com/v1beta/interactions")
        self.assertEqual(request_body["model"], "gemini-3.8-flash-lite-tts")
        self.assertEqual(request_body["input"][0]["content"][0]["text"], "Hello there.")
        self.assertEqual(
            request_body["input"][0]["content"][0]["annotations"][0]["type"],
            "speech_metadata"
        )
        self.assertEqual(
            request_body["input"][0]["content"][0]["annotations"][0]["style"],
            "warm, natural, friendly business receptionist; clear pronunciation, relaxed moderate pace, natural pauses, confident and helpful delivery"
        )
        voice = request_body["generation_config"]["speech_config"][0]["voice"]
        self.assertEqual(voice, "Kore")
        self.assertEqual(captured["timeout"], 45)
        self.assertEqual(result["mime_type"], "audio/wav")

        wav_bytes = base64.b64decode(result["audio"])
        self.assertEqual(wav_bytes, wav_buffer.getvalue())
        with wave.open(BytesIO(wav_bytes), "rb") as audio:
            self.assertEqual(audio.getnchannels(), 1)
            self.assertEqual(audio.getsampwidth(), 2)
            self.assertEqual(audio.getframerate(), 24000)
            self.assertEqual(audio.readframes(audio.getnframes()), pcm)


if __name__ == "__main__":
    unittest.main()
