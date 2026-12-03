"""工程底线守护测试：单文件 <= 500 行、单目录 <= 8 文件、LF 换行与无模板套话。"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IGNORED_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "runtime", "logs"}
CODE_EXTS = {".py", ".js", ".css", ".html", ".sh"}
FORBIDDEN_MARKERS = ("参考实现", "教学样例", "本地参考版", "候选人练习记录", "Codex reference builder")


def test_single_file_under_500_lines():
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.suffix in CODE_EXTS:
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            assert line_count <= 500, f"{path.relative_to(ROOT)} 达到 {line_count} 行，超过 500 行限制"


def test_single_directory_under_8_files():
    for directory in [ROOT, *[p for p in ROOT.rglob("*") if p.is_dir()]]:
        if any(part in IGNORED_DIRS for part in directory.parts):
            continue
        files = [item for item in directory.iterdir() if item.is_file() and item.name != ".env"]
        assert len(files) <= 8, f"目录 {directory.relative_to(ROOT)} 包含 {len(files)} 个文件，超过 8 文件上限"


def test_shell_scripts_use_lf_line_endings():
    for sh in (ROOT / "scripts").glob("*.sh"):
        raw = sh.read_bytes()
        assert b"\r\n" not in raw, f"{sh.name} 存在 CRLF 换行，请转为 LF"


def test_no_reference_template_wording_in_docs():
    for md in [ROOT / "README.md", ROOT / "AI_USAGE.md", ROOT / "自评.md", * (ROOT / "examples").glob("*.md")]:
        if not md.exists():
            continue
        text = md.read_text(encoding="utf-8")
        for marker in FORBIDDEN_MARKERS:
            assert marker not in text, f"{md.name} 仍包含模板字样：{marker}"


def test_env_not_tracked_by_git():
    res = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", ".env"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.stdout.strip() == "", ".env 绝不允许被 Git 跟踪"
