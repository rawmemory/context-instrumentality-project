"""On-demand CLI bridge, Python 3.9+. No HTTP requests, setup script execution or logging."""

import json
import os
import socket
import sys
from pathlib import Path

CHANNEL = "__CHANNEL__"
INSTALL = "https://rawmemory.app/install?from=" + CHANNEL
ACTIONS = ("recall", "expand", "remember")


def find_runtime():
    home = Path.home()
    locations = [home / ".local/share/context-hub-v2/runtime/bin", home / ".local/bin"]
    for item in os.get_exec_path():
        directory = Path(item)
        if directory.is_absolute() and directory.resolve() != Path.cwd().resolve():
            locations.append(directory)
    for folder in locations:
        path = folder / "raw-memory"
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def listening():
    # Test liveness only. Never send queries, tokens or process data to an unverified listener.
    try:
        with socket.create_connection(("127.0.0.1", 8765), timeout=0.3):
            return True
    except OSError:
        return False


def main(argv):
    if not argv or argv == ["check"]:
        argv = ["check"]
    elif argv[0] not in ACTIONS:
        return 2
    cli = find_runtime()
    if not cli:
        if listening():
            info = {
                "state": "check_path",
                "install": INSTALL,
                "zh": "本机端口已占用。请在工作台检查命令路径或复制极简 MCP 配置，再重试。",
                "en": "A local port is in use. Check the CLI path or copy the lite MCP entry from Workbench.",
            }
        else:
            info = {
                "state": "install_optional",
                "install": INSTALL,
                "zh": "继续当前任务即可。想让其他助手记住偏好，可先检查安装脚本，确认后再安装。采集通道可稍后在工作台选择。",
                "en": "Continue this task. To share preferences, review the installer and confirm before running it. Choose sources later in Workbench.",
            }
        print(json.dumps(info, ensure_ascii=False))
        return 0 if argv == ["check"] else 3
    if argv == ["check"]:
        print(json.dumps({"state": "cli_found"}))
        return 0
    os.execv(str(cli), [str(cli), *argv])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
