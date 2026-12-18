# -*- coding: utf-8 -*-
"""Chạy thử sever-cubase v2 trên máy local:
    python run_server_v2.py
Mở giao diện quản trị tại http://127.0.0.1:5000/admin
"""
from __future__ import annotations

import os
import sys

try:
    from dotenv import load_dotenv

    load_dotenv(".env.v2", override=False)
except ImportError:
    pass

from server_v2.app import create_app


def main() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5000"))
    app = create_app()
    cfg = app.extensions["server_v2_config"]
    print(f"[SERVER-V2] Database SQLite WAL: {cfg.db_path}")
    print(f"[SERVER-V2] Thu muc Backup JSON: {cfg.backup_dir}")
    print(f"[SERVER-V2] Giao dien Admin GUI: http://{host}:{port}/admin")
    app.run(host=host, port=port, debug=os.getenv("FLASK_DEBUG", "false").lower() == "true")


if __name__ == "__main__":
    sys.exit(main())
