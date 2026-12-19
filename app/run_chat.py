"""Run the local Final RAG and an isolated copy of HSE App on one booted iPhone."""

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "kt3/.cache/ios"
BUNDLE = "ru.hse.student.prototype.gigachat"


def main():
    """Собирает клиент для одного запущенного iPhone и держит сервер до выхода.

    Ключ GigaChat получает только сервер. В симулятор передаётся независимый
    токен локального API, действующий до остановки процесса."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tools-only", action="store_true", help="Запустить без Qdrant и GigaChat"
    )
    args = parser.parse_args()
    key = os.environ.pop("GIGACHAT_CREDENTIALS", None)
    if not args.tools_only and not key and not (ROOT / ".env").is_file():
        sys.exit("Задай GIGACHAT_CREDENTIALS в окружении или в .env в корне проекта.")
    devices = json.loads(
        subprocess.check_output(
            ["xcrun", "simctl", "list", "devices", "booted", "--json"]
        )
    )
    phones = [
        item["udid"]
        for runtime, items in devices["devices"].items()
        if ".iOS-" in runtime
        for item in items
        if "iPhone" in item["deviceTypeIdentifier"] and item["state"] == "Booted"
    ]
    if len(phones) != 1:
        sys.exit("Открой один симулятор iPhone в Xcode и запусти команду ещё раз.")
    phone = phones[0]
    token = secrets.token_hex(24)
    server_env = dict(
        os.environ, KT3_MOBILE_TOKEN=token, PYTHONPATH=str(ROOT / "kt3/src")
    )
    if key and not args.tools_only:
        server_env["GIGACHAT_CREDENTIALS"] = key
    command = [sys.executable, "-m", "fkn_assistant.mobile_api"]
    if args.tools_only:
        command.append("--tools-only")
    with subprocess.Popen(
        command,
        cwd=ROOT,
        env=server_env,
        stdout=subprocess.PIPE,
        text=True,
    ) as server:
        try:
            for line in server.stdout:
                print(line, end="", flush=True)
                if "http://127.0.0.1:18084/api/chat" in line:
                    break
            else:
                sys.exit("Сервер Ворона не запустился. Проверь настройки КТ3.")
            subprocess.run(
                [
                    "xcodebuild",
                    "-quiet",
                    "-project",
                    ROOT / "app/HSEApp.xcodeproj",
                    "-scheme",
                    "HSEApp",
                    "-configuration",
                    "Debug",
                    "-destination",
                    f"platform=iOS Simulator,id={phone}",
                    "-derivedDataPath",
                    BUILD,
                    f"PRODUCT_BUNDLE_IDENTIFIER={BUNDLE}",
                    "build",
                ],
                check=True,
            )
            app = BUILD / "Build/Products/Debug-iphonesimulator/HSEApp.app"
            subprocess.run(["xcrun", "simctl", "install", phone, app], check=True)
            subprocess.run(
                [
                    "xcrun",
                    "simctl",
                    "launch",
                    "--terminate-running-process",
                    phone,
                    BUNDLE,
                    "--assistant",
                ],
                env=dict(os.environ, SIMCTL_CHILD_KT3_MOBILE_TOKEN=token),
                check=True,
            )
            print("Ворон запущен. Для остановки сервера нажми Ctrl+C.", flush=True)
            sys.exit(server.wait())
        except KeyboardInterrupt:
            pass
        finally:
            if server.poll() is None:
                server.terminate()


if __name__ == "__main__":
    main()
