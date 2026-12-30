"""共享书目分层规则，按本机配置或进程环境定位底本。"""
import os
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent.parent
LOCAL = HERE / "sources.local.yaml"


def source_path(key: str) -> Path:
    variable = {"root": "HISTORY_SOURCE_ROOT", "db": "HISTORY_SOURCE_DB"}[key]
    value = os.environ.get(variable)
    if not value and LOCAL.is_file():
        config = yaml.safe_load(LOCAL.read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict):
            raise SystemExit(f"请检查 {LOCAL.name} 的 YAML 格式")
        value = config.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SystemExit(f"请复制 sources.local.example.yaml 为 {LOCAL.name} 并填写 {key}，或设置 {variable}")
    return (HERE / Path(value).expanduser()).resolve()


def catalog():
    return yaml.safe_load((HERE / "sources.yaml").read_text(encoding="utf-8"))


def database_uri():
    db = source_path("db")
    if not db.is_file():
        raise SystemExit("找不到底本索引，请检查 db 配置或先运行 build_src_index.py")
    return db.as_uri() + "?mode=ro"
