#!/usr/bin/env py -3
# -*- coding: utf-8 -*-
"""构建底本索引：殆知阁 v20 史藏 / 儒藏  →  SQLite 字面索引（FTS5 trigram）

产出的不是知识库、也不是向量 RAG，而是「可回检的字面索引」：
给定一句原文，能答出它在哪本书、哪一卷、上下文是什么；反过来，
给定一条条目里的说法，能判断底本里到底有没有这句话。

用法：
    python tools/scripts/build_src_index.py --dry-run           # 只列书目与分层
    python tools/scripts/build_src_index.py --only 旧唐书       # 只建指定书（先验证）
    python tools/scripts/build_src_index.py --tier 1            # 只建 tier1
    python tools/scripts/build_src_index.py                     # 全量

数据分层见 tools/sources.yaml。
"""

import argparse
import fnmatch
import re
import sqlite3
import sys
import time
from pathlib import Path

from source_config import catalog, source_path

RE_SUB = re.compile(r"<sub\b[^>]*>.*?</sub>", re.S)
RE_SUBCLS = re.compile(r'<sub\b[^>]*class="(note-[a-z]+)"[^>]*>(.*?)</sub>', re.S)
RE_TAG = re.compile(r"<[^>]{1,80}>")
RE_FN_DEF = re.compile(r"^\[\^([^\]]+)\]\s*[:：]\s*(.*)$")
RE_FN_REF = re.compile(r"\[\^[^\]]+\]")
RE_HEAD = re.compile(r"^#{1,6}\s*")
# 检索用的归一化：去掉全部标点与空白（trigram 索引里带标点会切断短语匹配）
RE_PUNC = re.compile(r"[\s\u3000。，、；：？！「」『』（）()《》〈〉…—－\-·,.;:?!\"'“”‘’\[\]【】]")
RE_VOL_GENERIC = [
    re.compile(r"^\s*●?\s*卷\s*第?\s*[一二三四五六七八九十百千零〇\d]+"),
    re.compile(r"^\s*[^\n]{0,10}?卷\s*第?\s*[一二三四五六七八九十百千零〇\d]+"),
    re.compile(r"^\s*[第]?[一二三四五六七八九十百千零〇\d]+\s*卷"),
]
CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
            "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNIT = {"十": 10, "百": 100, "千": 1000}


def cn2int(s: str) -> int | None:
    """汉字数字 → int（支持 十二 / 二十 / 一百零二 / 三百二十一）"""
    s = s.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in CN_DIGIT:
            cur = CN_DIGIT[ch]
        elif ch in CN_UNIT:
            unit = CN_UNIT[ch]
            if cur == 0:
                cur = 1
            total += cur * unit
            cur = 0
        else:
            return None
    return total + cur


def split_front(text: str):
    """返回 (frontmatter, 正文, 正文起始行偏移)；嵌套键压平为 a.b"""
    text = text.lstrip("\ufeff")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    if not m:
        return {}, text, 0
    fm, top = {}, None
    for line in m.group(1).split("\n"):
        if not line.strip():
            continue
        if re.match(r"^\s{2,}\S", line):          # 缩进行 = 上一键的子键
            k, _, v = line.strip().partition(":")
            if top and v.strip() and not k.strip().startswith("-"):
                fm[f"{top}.{k.strip()}"] = v.strip()
            continue
        if ":" in line:
            k, _, v = line.partition(":")
            top = k.strip()
            fm[top] = v.strip()
    return fm, text[m.end():], text[:m.end()].count("\n")


def title_of(fm: dict, fallback: str) -> str:
    """frontmatter 里 title.zh-hans 因 YAML 嵌套被压平后形如 zh-hans: 史记"""
    return (fm.get("title.zh-hans") or fm.get("title.zh-hant")
            or fm.get("zh-hans") or fm.get("zh-hant") or fallback)


def clean_lines(body: str):
    """把正文拆成 (段落文本, 原文) 列表；剥离标签/脚注标记，收集脚注定义。"""
    notes = []
    body = RE_SUBCLS.sub("", body)          # 夹注先整体剥离（已单独抽取）
    body = RE_SUB.sub("", body)
    body = RE_TAG.sub("", body)
    segs = []
    for raw_line in body.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        m = RE_FN_DEF.match(line)
        if m:
            notes.append(m.group(2).strip())
            continue
        line = RE_FN_REF.sub("", line)
        line = RE_HEAD.sub("", line).strip()
        line = line.strip("\u3000 ")
        if not line:
            continue
        if len(line) > 600:                  # 无换行的整卷文本（四库本/注本），按句号再切
            buf = ""
            for part in re.split(r"(?<=[。！？])", line):
                buf += part
                if len(buf) >= 400:
                    segs.append((buf, buf))
                    buf = ""
            if buf:
                segs.append((buf, buf))
            continue
        segs.append((line, line))
    return segs, notes


def pick_vol_regex(lines):
    for pat in RE_VOL_GENERIC:
        hits = [i for i, l in enumerate(lines) if pat.match(l[0])]
        if len(hits) >= 2:
            return pat, hits
    return None, []


def split_volumes(book, split: str):
    """返回 [(no, label, [(text, raw), ...]), ...]"""
    files = book["files"]
    if split == "file":
        out = []
        for f in files:
            fm, body = split_front(f.read_text(encoding="utf-8"))[:2]
            title = title_of(fm, f.stem)
            parts = title.split(None, 1)
            label = parts[1] if len(parts) == 2 and len(parts[0]) <= 6 else title
            no = None
            m = re.search(r"(\d+)", f.stem)
            if m:
                no = str(int(m.group(1)))
            segs, notes = clean_lines(body)
            out.append((no or f.stem, label or f.stem, segs, notes, f))
        return out

    if split == "regex":
        out = []
        for f in files:
            fm, body = split_front(f.read_text(encoding="utf-8"))[:2]
            raw_lines = body.split("\n")
            pat = None
            for cand in RE_VOL_GENERIC:
                if len([l for l in raw_lines if cand.match(RE_TAG.sub("", l).strip())]) >= 2:
                    pat = cand
                    break
            if not pat:
                segs, notes = clean_lines(body)
                out.append(("", title_of(fm, f.stem), segs, notes, f))
                continue

            # 第一遍：找出所有疑似卷标，按卷号去重（目录在前、正文在后 → 保留后者）
            marks = []
            for idx, l in enumerate(raw_lines):
                stripped = RE_TAG.sub("", l).strip()
                if not stripped or RE_FN_DEF.match(stripped) or not pat.match(stripped):
                    continue
                num = re.search(r"[一二三四五六七八九十百千零〇\d]+", stripped)
                no = cn2int(num.group(0)) if num else None
                if no is None:
                    continue
                marks.append((idx, no, stripped[:40]))
            if len(marks) < 2:
                segs, notes = clean_lines(body)
                out.append(("", title_of(fm, f.stem), segs, notes, f))
                continue

            last = {}
            for m in marks:
                last[m[1]] = m            # 同号取最后一次出现
            kept = sorted(last.values(), key=lambda x: x[0])
            if len(kept) != len(marks):
                pass                       # 有重复卷号（目录），已合并

            bounds = [(kept[i][0], kept[i + 1][0]) for i in range(len(kept) - 1)]
            bounds.append((kept[-1][0], len(raw_lines)))
            for (s0, s1), (_, no, label) in zip(bounds, kept):
                chunk = "\n".join(raw_lines[s0 + 1:s1])
                segs, notes = clean_lines(chunk)
                if not segs:
                    continue
                out.append((str(no), label, segs, notes, f))
            # 卷第一之前的序言/目录不丢，挂成第 0 卷
            head = "\n".join(raw_lines[:kept[0][0]])
            hs, hn = clean_lines(head)
            if sum(len(x[0]) for x in hs) > 200:
                out.insert(0, ("0", title_of(fm, f.stem) + "（卷首）", hs, hn, f))
        return out

    # whole
    out = []
    for f in files:
        fm, body = split_front(f.read_text(encoding="utf-8"))[:2]
        segs, notes = clean_lines(body)
        out.append(("", title_of(fm, f.stem), segs, notes, f))
    return out


def discover(root: Path, rules, only=None, cang=None):
    books = []
    files = []
    for c in (cang or ["史藏", "儒藏"]):
        d = root / c
        if d.exists():
            files.extend(sorted(d.rglob("*.md")))
    for f in files:
        rel = f.relative_to(root)
        parts = rel.parts
        hit = None
        for r in rules:
            depth = r["depth"]
            if len(parts) < depth:
                continue
            prefix = "/".join(parts[:depth])
            if fnmatch.fnmatchcase(prefix, r["pattern"]):
                hit = (r, prefix)
                break
        if not hit:
            continue
        rule, prefix = hit
        books.append({
            "prefix": prefix,
            "file": f,
            "rule": rule,
            "tier": int(rule.get("tier", 2)),
            "split": rule.get("split", "regex"),
            "script": rule.get("script", "simp"),
            "edition": rule.get("edition", ""),
        })
    if only:
        books = [b for b in books if only in b["prefix"] or only in b["file"].stem]

    grouped = {}
    for b in books:
        grouped.setdefault(b["prefix"], {"files": [], **{k: b[k] for k in
                          ("prefix", "rule", "tier", "split", "script", "edition")}})["files"].append(b["file"])

    out = []
    for prefix, g in grouped.items():
        parts = prefix.split("/")
        title = Path(parts[-1]).stem if parts[-1].endswith(".md") else parts[-1]
        out.append({"prefix": prefix, "title": title, "cat": parts[-2] if len(parts) > 1 else "",
                    "cang": parts[0], "files": g["files"], "tier": g["tier"],
                    "split": g["split"], "script": g["script"], "edition": g["edition"]})
    out.sort(key=lambda x: (x["tier"], x["prefix"]))
    return out


SCHEMA = """
PRAGMA journal_mode=OFF;
PRAGMA synchronous=OFF;
PRAGMA temp_store=MEMORY;
PRAGMA cache_size=-500000;
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE books(id INTEGER PRIMARY KEY, cang TEXT, cat TEXT, title TEXT, prefix TEXT UNIQUE,
                   edition TEXT, script TEXT, tier INT, nvol INT DEFAULT 0,
                   nchar INT DEFAULT 0, nseg INT DEFAULT 0);
CREATE TABLE vols(id INTEGER PRIMARY KEY, book_id INT, no TEXT, label TEXT, path TEXT, nchar INT DEFAULT 0);
CREATE TABLE segs(id INTEGER PRIMARY KEY, book_id INT, vol_id INT, seq INT, text TEXT, raw TEXT);
CREATE TABLE notes(id INTEGER PRIMARY KEY, book_id INT, vol_id INT, kind TEXT, cnt INT, text TEXT);
CREATE INDEX ix_vols_book ON vols(book_id);
CREATE INDEX ix_segs_vol ON segs(vol_id);
CREATE INDEX ix_segs_book ON segs(book_id);
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default=None)
    ap.add_argument("--tier", type=int, default=0, help="只建 <= 该 tier")
    ap.add_argument("--keep", action="store_true", help="不重建，追加")
    args = ap.parse_args()

    conf = catalog()
    root = source_path("root")
    if not root.exists():
        sys.exit(f"底本目录不存在: {root}")

    books = discover(root, conf["rules"], args.only, conf.get("cang"))
    if args.tier:
        books = [b for b in books if b["tier"] <= args.tier]
    if not books:
        sys.exit("没有匹配到书目，检查 sources.yaml 的 pattern/depth")

    if args.dry_run:
        tot = {}
        for b in books:
            size = sum(f.stat().st_size for f in b["files"])
            tot[b["tier"]] = tot.get(b["tier"], 0) + size
            print(f"  T{b['tier']} {b['split']:<6} {b['script']:<5} {len(b['files']):>5} 文件 "
                  f"{size/1e6:>8.1f} MB  {b['prefix']}")
        print()
        for t in sorted(tot):
            print(f"  tier{t}: {tot[t]/1e6:.0f} MB")
        print(f"  合计: {len(books)} 部  {sum(tot.values())/1e6:.0f} MB")
        return

    from opencc import OpenCC
    cc = OpenCC("t2s")

    db = source_path("db")
    if db.is_relative_to(root) or db.is_relative_to(Path(__file__).resolve().parents[2]):
        sys.exit("请把索引放在仓库和原始底本目录之外。")
    db.parent.mkdir(parents=True, exist_ok=True)
    if args.keep:
        con = sqlite3.connect(db.as_uri() + "?mode=rw", uri=True)
        if not con.execute("SELECT 1 FROM meta WHERE k='nbooks'").fetchone():
            sys.exit("--keep 仅用于已经建成的底本库")
    else:
        # 独占创建。试建和全量建库都不得删除或覆盖已有库。
        try:
            db.touch(exist_ok=False)
        except FileExistsError:
            sys.exit("目标文件已存在，未覆盖。请将 db 改为新的文件名后重试。")
        con = sqlite3.connect(db)
    if not args.keep:
        con.executescript(SCHEMA)
    con.execute("INSERT OR REPLACE INTO meta VALUES('built_at', datetime('now','localtime'))")

    t_all = time.time()
    stats = []
    for i, b in enumerate(books, 1):
        t0 = time.time()
        if args.keep:                       # 覆盖同名书目，避免重复入库
            old = con.execute("SELECT id FROM books WHERE prefix=?", (b["prefix"],)).fetchone()
            if old:
                oid = old[0]
                for tbl in ("segs", "notes", "vols"):
                    con.execute(f"DELETE FROM {tbl} WHERE book_id=?", (oid,))
                con.execute("DELETE FROM books WHERE id=?", (oid,))
        cur = con.execute(
            "INSERT INTO books(cang,cat,title,prefix,edition,script,tier) VALUES(?,?,?,?,?,?,?)",
            (b["cang"], b["cat"], b["title"], b["prefix"], b["edition"], b["script"], b["tier"]))
        bid = cur.lastrowid
        vols = split_volumes(b, b["split"])
        nchar = nseg = 0
        for vo, (no, label, segs, notes, f) in enumerate(vols, 1):
            if not segs or sum(len(x[0]) for x in segs) < 8:
                continue
            vc = con.execute("INSERT INTO vols(book_id,no,label,path) VALUES(?,?,?,?)",
                             (bid, no, label, str(f.relative_to(root))))
            vid = vc.lastrowid
            rows, vchar = [], 0
            for si, (text, _raw) in enumerate(segs, 1):
                if len(text) < 2:
                    continue
                if b["script"] == "trad":
                    disp = cc.convert(text)
                    rows.append((bid, vid, si, RE_PUNC.sub("", disp), text))
                else:
                    rows.append((bid, vid, si, RE_PUNC.sub("", text), None))
                vchar += len(text)
            if not rows:
                continue
            con.executemany("INSERT INTO segs(book_id,vol_id,seq,text,raw) VALUES(?,?,?,?,?)", rows)
            con.execute("UPDATE vols SET nchar=? WHERE id=?", (vchar, vid))
            nchar += vchar
            nseg += len(rows)
            for k, nt in enumerate(notes):
                con.execute("INSERT INTO notes(book_id,vol_id,kind,cnt,text) VALUES(?,?,?,?,?)",
                            (bid, vid, "校勘记", k + 1, nt[:2000]))
        con.execute("UPDATE books SET nvol=?,nchar=?,nseg=? WHERE id=?", (len(vols), nchar, nseg, bid))
        con.commit()
        stats.append((b, nchar, nseg, time.time() - t0))
        print(f"[{i:>3}/{len(books)}] T{b['tier']} {b['title']:<22} {len(vols):>4}卷 "
              f"{nchar/1e4:>7.1f}万字 {nseg:>6}段 {time.time()-t0:>5.1f}s", flush=True)

    print("\n构建 FTS5 trigram 索引（仅 tier<=2）…")
    t0 = time.time()
    con.execute("DROP TABLE IF EXISTS segs_fts")
    con.execute("CREATE VIRTUAL TABLE segs_fts USING fts5(text, content='segs', content_rowid='id', tokenize='trigram')")
    con.execute("INSERT INTO segs_fts(rowid,text) SELECT s.id, s.text FROM segs s "
                "JOIN books b ON b.id=s.book_id WHERE b.tier<=2")
    con.commit()
    print(f"  索引完成 {time.time()-t0:.0f}s")

    con.execute("ANALYZE")
    con.commit()
    tot_char = con.execute("SELECT SUM(nchar) FROM books").fetchone()[0] or 0
    idx_char = con.execute("SELECT SUM(b.nchar) FROM books b WHERE b.tier<=2").fetchone()[0] or 0
    con.execute("INSERT OR REPLACE INTO meta VALUES('total_chars',?)", (str(tot_char),))
    con.execute("INSERT OR REPLACE INTO meta VALUES('indexed_chars',?)", (str(idx_char),))
    con.execute("INSERT OR REPLACE INTO meta VALUES('nbooks',?)", (str(len(books)),))
    con.commit()
    con.close()

    bad = [(b, v, c) for b, v, c, _ in stats if v == 1 and c > 2000000]
    if bad:
        print(f"\n⚠ 卷次未细分（单卷 > 200 万字，检索可用但引文只能到书名）：")
        for b, v, c in bad:
            print(f"    {b['title']:<20} {c/1e4:.0f} 万字")

    print(f"\n完成：{len(books)} 部，入库 {tot_char/1e8:.2f} 亿字，其中索引 {idx_char/1e8:.2f} 亿字")
    print(f"库文件 {db}  {db.stat().st_size/1e9:.2f} GB   总耗时 {time.time()-t_all:.0f}s")


if __name__ == "__main__":
    main()
