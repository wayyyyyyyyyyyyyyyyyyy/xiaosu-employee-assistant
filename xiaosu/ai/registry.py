"""多模型供应商注册表：支持 DeepSeek、备用供应商热切换、自动降级与费用估算。"""

from __future__ import annotations

from xiaosu.config import ModelProfile, load_model_profiles


class ModelRegistry:
    """按环境变量实时构建的模型目录与计费估算器。"""

    def __init__(self, profiles: list[ModelProfile] | None = None):
        self._profiles = profiles if profiles is not None else load_model_profiles()
        self._by_id = {p.id: p for p in self._profiles}

    @classmethod
    def from_env(cls) -> ModelRegistry:
        return cls(load_model_profiles())

    def get(self, model_id: str) -> ModelProfile | None:
        return self._by_id.get(model_id)

    def list_models(self) -> list[dict]:
        return [
            {
                "id": p.id,
                "provider": p.provider,
                "label": p.label,
                "configured": p.is_configured(),
                "is_mock": p.is_mock,
                "model_name": p.model_name or p.id,
            }
            for p in self._profiles
        ]

    def fallback_for(self, primary_id: str) -> ModelProfile | None:
        """为主模型寻找一个已配置 API Key 的其他在线供应商模型作为故障备选。"""
        primary = self.get(primary_id)
        for p in self._profiles:
            if p.is_mock or p.id == primary_id:
                continue
            if primary and p.provider == primary.provider and p.id == primary.id:
                continue
            if p.is_configured():
                return p
        return None

    def estimate_cost(self, model_id: str, prompt_tokens: int, completion_tokens: int) -> float:
        profile = self.get(model_id)
        if not profile or profile.is_mock:
            return 0.0
        cost = (
            prompt_tokens * profile.input_price_per_m + completion_tokens * profile.output_price_per_m
        ) / 1_000_000.0
        return round(cost, 6)
