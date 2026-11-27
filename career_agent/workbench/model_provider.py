"""统一模型提供方配置与多模态路由（不保存或回显密钥）。"""

from dataclasses import dataclass
import os

from dotenv import load_dotenv

from career_agent.agents.qwen_agent import DEFAULT_QWEN_MODEL


DEFAULT_VISION_MODEL = "qwen3-vl-plus"
DEFAULT_SEARCH_MODEL = "qwen-plus"
SUPPORTED_PROVIDERS = {"qwen", "deepseek"}


@dataclass(frozen=True)
class ModelConfig:
    """本机非敏感模型路由配置。"""

    provider: str = "qwen"
    text_model: str = DEFAULT_QWEN_MODEL
    vision_model: str = DEFAULT_VISION_MODEL
    search_model: str = DEFAULT_SEARCH_MODEL


def load_model_config() -> ModelConfig:
    """从本地环境变量读取模型提供方与型号配置，不读取或暴露密钥。"""
    load_dotenv()
    provider = (os.getenv("CAREER_AGENT_PROVIDER") or "qwen").strip().lower()
    if provider == "deepseek":
        raise NotImplementedError("DeepSeek 提供方接口已预留，当前版本尚未开放联调。")
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError("不支持的模型提供方配置。")
    text_model = (os.getenv("CAREER_AGENT_TEXT_MODEL") or DEFAULT_QWEN_MODEL).strip() or DEFAULT_QWEN_MODEL
    vision_model = (os.getenv("CAREER_AGENT_VISION_MODEL") or DEFAULT_VISION_MODEL).strip() or DEFAULT_VISION_MODEL
    search_model = (os.getenv("CAREER_AGENT_SEARCH_MODEL") or DEFAULT_SEARCH_MODEL).strip() or DEFAULT_SEARCH_MODEL
    return ModelConfig(provider=provider, text_model=text_model, vision_model=vision_model, search_model=search_model)


def has_image_content(messages) -> bool:
    """判断消息列表中是否包含图像输入片段。"""
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(isinstance(part, dict) and part.get("type") == "image_url" for part in content):
            return True
    return False


def select_chat_model(messages, config: ModelConfig | None = None) -> str:
    """纯文本走文本模型，含图像片段时自动路由至视觉模型。"""
    active = config or load_model_config()
    return active.vision_model if has_image_content(messages) else active.text_model


def public_model_info(config: ModelConfig | None = None) -> dict:
    """返回可公开展示的非敏感模型路由摘要。"""
    active = config or load_model_config()
    return {
        "provider": active.provider,
        "text_model": active.text_model,
        "vision_model": active.vision_model,
        "search_model": active.search_model,
    }
