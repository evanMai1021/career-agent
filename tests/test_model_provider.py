import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.model_provider import (
    DEFAULT_SEARCH_MODEL,
    DEFAULT_VISION_MODEL,
    ModelConfig,
    has_image_content,
    load_model_config,
    public_model_info,
    select_chat_model,
)


class ModelProviderTests(unittest.TestCase):
    def test_text_and_vision_routing(self):
        cfg = ModelConfig(provider="qwen", text_model="qwen3.8-flash", vision_model="qwen3-vl-plus", search_model="qwen-plus")
        text_msgs = [{"role": "user", "content": "解释列表和元组"}]
        image_msgs = [{"role": "user", "content": [{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}]}]
        self.assertFalse(has_image_content(text_msgs))
        self.assertTrue(has_image_content(image_msgs))
        self.assertEqual(select_chat_model(text_msgs, cfg), "qwen3.8-flash")
        self.assertEqual(select_chat_model(image_msgs, cfg), "qwen3-vl-plus")

    def test_env_overrides_and_deepseek_placeholder(self):
        with patch("career_agent.workbench.model_provider.load_dotenv"), patch.dict(os.environ, {}, clear=True):
            cfg = load_model_config()
            self.assertEqual(cfg.provider, "qwen")
            self.assertEqual(cfg.vision_model, DEFAULT_VISION_MODEL)
            self.assertEqual(cfg.search_model, DEFAULT_SEARCH_MODEL)

        with patch("career_agent.workbench.model_provider.load_dotenv"), patch.dict(
            os.environ,
            {
                "CAREER_AGENT_PROVIDER": "qwen",
                "CAREER_AGENT_TEXT_MODEL": "qwen-max",
                "CAREER_AGENT_VISION_MODEL": "qwen-vl-max",
                "CAREER_AGENT_SEARCH_MODEL": "qwen-plus-latest",
            },
            clear=True,
        ):
            info = public_model_info()
            self.assertEqual(info, {
                "provider": "qwen",
                "text_model": "qwen-max",
                "vision_model": "qwen-vl-max",
                "search_model": "qwen-plus-latest",
            })

        with patch("career_agent.workbench.model_provider.load_dotenv"), patch.dict(
            os.environ, {"CAREER_AGENT_PROVIDER": "deepseek"}, clear=True
        ), self.assertRaises(NotImplementedError):
            load_model_config()

        with patch("career_agent.workbench.model_provider.load_dotenv"), patch.dict(
            os.environ, {"CAREER_AGENT_PROVIDER": "unknown-vendor"}, clear=True
        ), self.assertRaises(ValueError):
            load_model_config()

    def test_chat_config_exposes_model_routing_without_secrets(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "career_agent.workbench.model_provider.load_dotenv"
        ), patch.dict(os.environ, {"DASHSCOPE_API_KEY": "sk-secret-do-not-expose"}, clear=True):
            app = create_import_app(port=8145, workspace_enabled=True, workspace_data_dir=directory)
            client = TestClient(app, base_url="http://127.0.0.1:8145", client=("127.0.0.1", 12345))
            resp = client.get("/workspace/api/chat-config", headers={"x-careeragent-workspace": "local-workbench"})
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["mode"], "disabled")
            self.assertEqual(data["model_config"]["vision_model"], DEFAULT_VISION_MODEL)
            self.assertNotIn("sk-secret", resp.text)


if __name__ == "__main__":
    unittest.main()
