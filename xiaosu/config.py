"""强类型应用配置与多模型供应商注册配置。"""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import BaseModel, Field


class ModelProfile(BaseModel):
    """单个可调度对话模型的配置描述。"""

    id: str
    provider: str
    label: str
    api_key_env: str = ""
    base_url: str = ""
    model_name: str = ""
    input_price_per_m: float = 0.0
    output_price_per_m: float = 0.0
    supports_tools: bool = True
    is_mock: bool = False

    def resolve_api_key(self) -> str:
        """动态读取当前环境变量中的密钥，避免密钥常驻序列化对象。"""
        if not self.api_key_env:
            return ""
        return os.getenv(self.api_key_env, "").strip()

    def is_configured(self) -> bool:
        """Mock 永远可用；在线模型需要具备非空密钥和端点。"""
        if self.is_mock:
            return True
        return bool(self.resolve_api_key() and self.base_url and self.model_name)


class EmbeddingConfig(BaseModel):
    """可选外部 Embedding 配置。"""

    api_key: str = ""
    base_url: str = ""
    model: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)


class AppConfig(BaseModel):
    """运行期全局配置快照。"""

    root_dir: Path
    default_model: str = "deepseek-chat"
    enable_fallback: bool = True
    public_base_url: str = "http://127.0.0.1:8765"
    host: str = "127.0.0.1"
    port: int = 8765
    admin_password: str = ""
    feishu_configured: bool = False
    dingtalk_configured: bool = False
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    models: list[ModelProfile] = Field(default_factory=list)


def load_model_profiles() -> list[ModelProfile]:
    """从环境变量构造全部已登记模型配置（含 DeepSeek、备用供应商与离线 Mock）。"""
    ds_base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").strip()
    ds_chat = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    ds_r1 = os.getenv("DEEPSEEK_REASONER_MODEL", "deepseek-reasoner").strip() or "deepseek-reasoner"

    profiles: list[ModelProfile] = [
        ModelProfile(
            id="deepseek-chat",
            provider="deepseek",
            label=f"DeepSeek ({ds_chat})",
            api_key_env="DEEPSEEK_API_KEY",
            base_url=ds_base,
            model_name=ds_chat,
            input_price_per_m=2.0,
            output_price_per_m=8.0,
            supports_tools=True,
        ),
        ModelProfile(
            id="deepseek-reasoner",
            provider="deepseek",
            label=f"DeepSeek 深度推理 ({ds_r1})",
            api_key_env="DEEPSEEK_API_KEY",
            base_url=ds_base,
            model_name=ds_r1,
            input_price_per_m=4.0,
            output_price_per_m=16.0,
            supports_tools=True,
        ),
    ]

    sec_name = os.getenv("SECONDARY_PROVIDER_NAME", "qwen").strip() or "secondary"
    sec_base = os.getenv("SECONDARY_BASE_URL", "").strip()
    sec_model = os.getenv("SECONDARY_MODEL", "").strip()
    if sec_base or sec_model or os.getenv("SECONDARY_API_KEY", "").strip():
        profiles.append(
            ModelProfile(
                id=sec_name,
                provider=sec_name,
                label=f"{sec_name} ({sec_model or '未指定模型'})",
                api_key_env="SECONDARY_API_KEY",
                base_url=sec_base,
                model_name=sec_model,
                input_price_per_m=2.0,
                output_price_per_m=6.0,
                supports_tools=True,
            )
        )

    profiles.append(
        ModelProfile(
            id="mock",
            provider="local",
            label="离线 Mock 引擎（测试/演示用）",
            is_mock=True,
            supports_tools=True,
        )
    )
    return profiles


def load_config(root_dir: Path) -> AppConfig:
    """读取当前环境变量生成配置对象。"""
    profiles = load_model_profiles()
    default_model = os.getenv("DEFAULT_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    if not any(m.id == default_model for m in profiles):
        default_model = profiles[0].id
    return AppConfig(
        root_dir=root_dir,
        default_model=default_model,
        enable_fallback=os.getenv("ENABLE_MODEL_FALLBACK", "true").lower() in {"1", "true", "yes"},
        public_base_url=os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8765").strip(),
        host=os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=int(os.getenv("PORT", "8765")),
        admin_password=os.getenv("ADMIN_PASSWORD", "").strip(),
        feishu_configured=bool(os.getenv("FEISHU_APP_ID", "").strip() and os.getenv("FEISHU_APP_SECRET", "").strip()),
        dingtalk_configured=bool(
            os.getenv("DINGTALK_CLIENT_ID", "").strip() and os.getenv("DINGTALK_CLIENT_SECRET", "").strip()
        ),
        embedding=EmbeddingConfig(
            api_key=os.getenv("EMBEDDING_API_KEY", "").strip(),
            base_url=os.getenv("EMBEDDING_BASE_URL", "").strip(),
            model=os.getenv("EMBEDDING_MODEL", "").strip(),
        ),
        models=profiles,
    )
