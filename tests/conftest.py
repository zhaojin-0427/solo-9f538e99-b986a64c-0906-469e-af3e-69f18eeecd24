"""测试夹具：每个用例独立的临时 SQLite 文件 + 全新加载的应用。"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile

import pytest


def _fresh_app_modules(db_path: str):
    """在干净的模块缓存中加载 app.*，确保引擎指向本次临时库。"""
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    os.environ["CUE_DB_PATH"] = db_path
    main_module = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    return main_module, database


@pytest.fixture()
def client():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    main_module, database = _fresh_app_modules(tmp.name)
    database.init_db()

    from fastapi.testclient import TestClient

    with TestClient(main_module.app) as c:
        yield c

    database.engine.dispose()
    if os.path.exists(tmp.name):
        os.unlink(tmp.name)
