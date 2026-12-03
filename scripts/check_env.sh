#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
export UV_CACHE_DIR="${UV_CACHE_DIR:-runtime/uv-cache}"
uv sync --locked --python 3.12 >/dev/null
exec uv run --no-sync python - <<'PY'
import asyncio
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

from xiaosu.ai.provider import OpenAICompatClient, ProviderError

root = Path.cwd()
env_path = root / ".env"
if not env_path.exists():
    print("[缺失] 未找到 .env 文件，请先复制 .env.example 为 .env。")
    raise SystemExit(1)

load_dotenv(env_path, override=True)
print("=== 「小苏」本地配置与连通性自检 ===")
print(f"默认模型 DEFAULT_MODEL: {os.getenv('DEFAULT_MODEL', 'deepseek-chat')}")

async def check_deepseek() -> bool:
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").strip()
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    if not key:
        print("[待填写] DEEPSEEK_API_KEY 为空 -> 请在 .env 填入你的 DeepSeek 密钥。")
        return False
    try:
        async with httpx.AsyncClient(timeout=12.0) as cli:
            res = await OpenAICompatClient(cli, base, key, model).probe()
        print(f"[通过] DeepSeek ({model}) 连通正常，测试回复: {res.get('reply', 'OK')}")
        return True
    except ProviderError as exc:
        print(f"[失败] DeepSeek 连通失败: {exc}")
        return False

async def check_feishu() -> bool:
    app_id = os.getenv("FEISHU_APP_ID", "").strip()
    secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    if not app_id or not secret:
        print("[待填写] FEISHU_APP_ID 或 FEISHU_APP_SECRET 为空 -> 请在 .env 填入飞书自建应用凭据。")
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as cli:
            tok_resp = await cli.post(
                "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                json={"app_id": app_id, "app_secret": secret},
            )
            tok_data = tok_resp.json()
            if tok_data.get("code", -1) != 0:
                print(f"[失败] 飞书 App 凭据校验失败 code={tok_data.get('code')} msg={tok_data.get('msg')}")
                return False
            token = tok_data.get("tenant_access_token", "")
            bot_resp = await cli.get(
                "https://open.feishu.cn/open-apis/bot/v3/info",
                headers={"Authorization": f"Bearer {token}"},
            )
            bot_data = bot_resp.json()
            if bot_data.get("code", -1) != 0:
                print(f"[警告] 飞书凭据有效，但查询机器人信息异常（请确认已在应用能力中开启机器人）: {bot_data.get('msg')}")
                return False
            bot_name = (bot_data.get("bot") or {}).get("app_name") or "小苏"
            print(f"[通过] 飞书应用凭据有效，机器人名称：{bot_name}")
            return True
    except Exception as exc:
        print(f"[失败] 连接飞书开放平台异常: {type(exc).__name__}")
        return False

async def run_all() -> int:
    ok_ds = await check_deepseek()
    ok_fs = await check_feishu()
    if ok_ds and ok_fs:
        print("全部核心配置已就绪！下一步可运行：bash scripts/start.sh")
        return 0
    print("提示：请打开项目根目录 .env 补齐上述 [待填写] 项后重新运行 bash scripts/check_env.sh。")
    return 0

raise SystemExit(asyncio.run(run_all()))
PY
