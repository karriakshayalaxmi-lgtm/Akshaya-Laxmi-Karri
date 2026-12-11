import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from config import get_setting


class ConfigTests(unittest.TestCase):
    def test_environment_has_precedence(self):
        fake_streamlit = SimpleNamespace(secrets={"APP_PASSWORD": "cloud-secret"})
        with patch.dict(os.environ, {"APP_PASSWORD": "process-env"}):
            with patch.dict(sys.modules, {"streamlit": fake_streamlit}):
                self.assertEqual(get_setting("APP_PASSWORD"), "process-env")

    def test_streamlit_secrets_fallback(self):
        fake_streamlit = SimpleNamespace(secrets={"GEMINI_API_KEY": "secret-from-cloud"})
        with patch.dict(os.environ, {}, clear=True):
            with patch.dict(sys.modules, {"streamlit": fake_streamlit}):
                self.assertEqual(get_setting("GEMINI_API_KEY"), "secret-from-cloud")

    def test_missing_setting_uses_default(self):
        fake_streamlit = SimpleNamespace(secrets={})
        with patch.dict(os.environ, {}, clear=True):
            with patch.dict(sys.modules, {"streamlit": fake_streamlit}):
                self.assertEqual(get_setting("UNSET_KEY", "fallback"), "fallback")


if __name__ == "__main__":
    unittest.main()
