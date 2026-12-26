from __future__ import annotations

import argparse
import logging

import uvicorn

from backend.api.app import create_app
from backend.config import Settings
from backend.security.auth import load_or_create_token


def main() -> None:
    parser = argparse.ArgumentParser(prog="callllm")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the private management server")
    sub.add_parser("token", help="print the token the desktop app needs")
    args = parser.parse_args()
    settings = Settings()
    if args.command == "token":
        print(load_or_create_token(settings.token_path))
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_config=None)


if __name__ == "__main__":
    main()
