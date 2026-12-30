"""从项目根目录运行。首次设置只需要标准库和 Git。"""
import argparse
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import venv

PROJECT = Path(__file__).resolve().parent
TOOLS = PROJECT / "tools/"
CONFIG = TOOLS / "sources.local.yaml"
URL = "https://github.com/daizhige-org/daizhigev20.git"
# 固定 data 分支的已核对版本，避免不同日期安装时悄悄换底本。
REV = "aa4505573e2ee426be2a4c5aac232839d4815f69"


def run(*args, **kw):
    subprocess.run([str(a) for a in args], check=True, **kw)


def interpreter(base):
    folder = base / f"venv-{sys.version_info.major}.{sys.version_info.minor}"
    py = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.is_file():
        print("正在创建检索工具专用的 Python 环境…", flush=True)
        venv.create(folder, with_pip=True)
    probe = """import importlib.metadata as m, sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    name, version = line.split("==")
    if m.version(name) != version: sys.exit(1)
import yaml
from opencc import OpenCC
OpenCC("t2s")
"""
    req = TOOLS / "requirements.txt"
    if subprocess.run([py, "-c", probe, req], stderr=subprocess.DEVNULL).returncode:
        print("正在安装 PyYAML 和 OpenCC…", flush=True)
        run(py, "-m", "pip", "install", "--disable-pip-version-check", "-r", req)
        run(py, "-c", probe, req)
    return py


def download(base, trial):
    target = base / (("trial-" if trial else "data-") + REV[:12])
    if not shutil.which("git"):
        raise SystemExit("请先安装 Git，或用 --root 指定已下载的底本目录。")
    if target.exists():
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=target).decode().strip()
        if head != REV:
            raise SystemExit("已有底本目录版本不符，请用 --root 明确指定材料。")
        return target
    print("正在从殆知阁下载《旧唐书》…" if trial else "正在从殆知阁下载史藏和儒藏…", flush=True)
    patterns = "/史藏/正史/旧唐书/\n" if trial else "/史藏/\n/儒藏/\n"
    # 检出成功后再命名。下载失败时只清理本次创建的临时目录。
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        checkout = Path(tmp) / "source"

        def git(*args, **kw):
            run("git", "-c", "core.longpaths=true", "-C", checkout, *args, **kw)

        checkout.mkdir()
        git("init", "-q")
        git("remote", "add", "origin", URL)
        git("config", "remote.origin.promisor", "true")
        git("config", "remote.origin.partialclonefilter", "blob:none")
        git("fetch", "--depth=1", "--filter=blob:none", "--no-tags", "origin", REV)
        git("sparse-checkout", "set", "--no-cone", "--stdin", input=patterns.encode("utf-8"))
        git("checkout", "--detach", REV)
        checkout.rename(target)
    return target


def validate(db, trial=False):
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        count = con.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        n = con.execute("SELECT v FROM meta WHERE k='nbooks'").fetchone()
        if not n or int(n[0]) != count or not count:
            raise SystemExit("书目元数据不完整，未覆盖已有文件。")
        if not con.execute("SELECT 1 FROM segs_fts WHERE segs_fts MATCH '贞观元年' LIMIT 1").fetchone():
            raise SystemExit("未检出「贞观元年」，请核对底本版本。")
        if not trial:
            sections = {r[0] for r in con.execute("SELECT DISTINCT cang FROM books WHERE nseg>0")}
            if not {"史藏", "儒藏"} <= sections:
                raise SystemExit("未同时检出史藏和儒藏，未启用此索引。")
        print(f"检索通过，共 {count} 部。", flush=True)
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", action="store_true", help="只取《旧唐书》，独立试建，不修改正式配置")
    parser.add_argument("--root", type=Path, help="复用已有 Markdown 底本目录，跳过下载")
    parser.add_argument("--home", type=Path, default=Path.home() / "history-sources",
                        help="指定仓库外的工具和数据库存放目录")
    parser.add_argument("--search", nargs=argparse.REMAINDER, help="使用配置好的索引，后接检索参数")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        raise SystemExit("需要 Python 3.10 或以上版本，建议使用 3.12。")
    base = args.home.expanduser().resolve()
    if base.is_relative_to(PROJECT):
        raise SystemExit("请用 --home 选择项目外的独立目录。")
    with sqlite3.connect(":memory:") as con:
        con.execute("CREATE VIRTUAL TABLE t USING fts5(text, tokenize=trigram)")
    base.mkdir(parents=True, exist_ok=True)
    py = interpreter(base)
    search = TOOLS / "scripts/search_src.py"
    if args.search is not None:
        run(py, "-X", "utf8", search, *args.search)
        return
    if not args.trial and (CONFIG.exists() or os.environ.get("HISTORY_SOURCE_DB")):
        print("检测到已有配置，仅检查当前数据库。", flush=True)
        run(py, "-X", "utf8", search, "--stats")
        return

    stored = os.environ.get("HISTORY_SOURCE_ROOT")
    source = args.root or (Path(stored) if stored else None)
    output = base / ("trial.db" if args.trial else "src.db")
    if not output.exists() and shutil.disk_usage(base).free < (1 if args.trial else 14) * 1024**3:
        raise SystemExit("可用空间不足。试建预留 1 GiB，全量预留 14 GiB，可用 --home 更换位置。")
    root = source.expanduser().resolve() if source else download(base, args.trial)
    required = ["史藏/正史/旧唐书"] if args.trial else ["史藏", "儒藏"]
    if not all((root / folder).is_dir() for folder in required):
        raise SystemExit("底本目录不完整，请检查 --root 所选层级。")
    env = dict(os.environ, HISTORY_SOURCE_ROOT=str(root), HISTORY_SOURCE_DB=str(output))
    if output.exists():
        validate(output, args.trial)
    else:
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            staged = Path(tmp) / "new.db"
            env["HISTORY_SOURCE_DB"] = str(staged)
            extra = ["--only", "旧唐书", "--tier", "1"] if args.trial else []
            run(py, "-X", "utf8", TOOLS / "scripts/build_src_index.py", *extra, env=env)
            validate(staged, args.trial)
            # 同一文件系统内无覆盖发布。并发运行也不会替换已有数据库。
            if os.name == "nt":
                staged.rename(output)  # Windows 在目标已存在时拒绝重命名
            else:
                os.link(staged, output)
        env["HISTORY_SOURCE_DB"] = str(output)
    run(py, "-X", "utf8", search, "--ref", "旧唐书 3", "--head", "1", env=env)
    if args.trial:
        print("试建成功。正式配置未变，去掉 --trial 可建立完整索引。")
    else:
        with CONFIG.open("x", encoding="utf-8") as fh:
            json.dump({"root": str(root), "db": str(output)}, fh, ensure_ascii=False, indent=2)
        print("配置完成。可运行 python setup_sources.py --search --stats")


if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        sys.exit(f"配置中止，未覆盖原数据库。请查看上方提示和 SOURCE_DATABASE.md。\n{exc}")
