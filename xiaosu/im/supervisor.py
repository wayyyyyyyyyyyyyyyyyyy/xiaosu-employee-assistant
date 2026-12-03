"""多端 IM 子进程生命周期管理器（按环境变量同时托管飞书与钉钉长连接）。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO


@dataclass
class _ManagedProcess:
    channel: str
    proc: subprocess.Popen
    log_handle: IO[str]


class IMSupervisor:
    """随 FastAPI lifespan 启停各 IM 通道子进程并集中维护连接心跳表。"""

    def __init__(self, root_dir: Path, logs_dir: Path, bridge_token: str):
        self.root_dir = root_dir
        self.logs_dir = logs_dir
        self.bridge_token = bridge_token
        self.processes: list[_ManagedProcess] = []
        self.statuses: dict[str, tuple[bool, str, float]] = {
            "feishu": (False, "未配置飞书凭据", 0.0),
            "dingtalk": (False, "未配置钉钉凭据", 0.0),
        }

    def start(self) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "BRIDGE_TOKEN": self.bridge_token}

        if os.getenv("FEISHU_APP_ID", "").strip() and os.getenv("FEISHU_APP_SECRET", "").strip():
            self._spawn("feishu", "xiaosu.im.feishu", "feishu.log", env)
        if os.getenv("DINGTALK_CLIENT_ID", "").strip() and os.getenv("DINGTALK_CLIENT_SECRET", "").strip():
            self._spawn("dingtalk", "xiaosu.im.dingtalk", "dingtalk.log", env)

    def _spawn(self, channel: str, module: str, log_file: str, env: dict[str, str]) -> None:
        self.statuses[channel] = (False, f"{channel} 桥接进程启动中", time.time())
        handle = (self.logs_dir / log_file).open("a", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", module],
            cwd=self.root_dir,
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
        self.processes.append(_ManagedProcess(channel=channel, proc=proc, log_handle=handle))

    def update_status(self, channel: str, connected: bool, detail: str) -> None:
        self.statuses[channel] = (connected, detail, time.time())

    def snapshot(self) -> dict[str, dict]:
        now = time.time()
        out: dict[str, dict] = {}
        for channel, (connected, detail, last_ts) in self.statuses.items():
            if last_ts and now - last_ts > 40:
                out[channel] = {"connected": False, "detail": "心跳超时，等待通道重连"}
            else:
                out[channel] = {"connected": connected, "detail": detail}
        return out

    def stop(self) -> None:
        for item in self.processes:
            if item.proc.poll() is None:
                item.proc.terminate()
                try:
                    item.proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    item.proc.kill()
                    item.proc.wait()
            item.log_handle.close()
        self.processes.clear()
