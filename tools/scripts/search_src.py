#!/usr/bin/env py -3
# -*- coding: utf-8 -*-
"""检索底本索引（src.db）

    python tools/scripts/search_src.py "贞观元年以前"            # 短语检索
    python tools/scripts/search_src.py --book 旧唐书 "突厥 颉利"  # 限定书目
    python tools/scripts/search_src.py --verify "臣闻天子之职莫大于礼，礼莫大于分，分莫大于礼名"
    python tools/scripts/search_src.py --notes "各本原作"        # 查校勘记
    python tools/scripts/search_src.py --full "松江府"            # 含 tier3（方志等）

--verify 是本工具的核心：逐字回溯，告诉你在第几个字开始与底本分歧，
以及底本此处原文是什么。
"""

import argparse
import difflib
import re
import sqlite3

from source_config import database_uri
from opencc import OpenCC

ORDER = """CASE b.cat WHEN '正史' THEN 0 WHEN '编年' THEN 1 WHEN '政书' THEN 2
          WHEN '纪事本末' THEN 3 WHEN '载记' THEN 4 WHEN '史评' THEN 5
          WHEN '职官' THEN 6 WHEN '别史' THEN 7 ELSE 8 END"""
CC = OpenCC("t2s")
PUNC = r"[\s\u3000。，、；：？！「」『』（）()《》〈〉…—－\-·,.;:?!\"'“”‘’\[\]【】]"
RE_PUNC = re.compile(PUNC)


def norm(s: str) -> str:
    return RE_PUNC.sub("", CC.convert(s))


def connect():
    return sqlite3.connect(database_uri(), uri=True)


def citation(row):
    title, label, no = row[0], row[1], row[2]
    if label:
        label = re.sub(r"^[●○\s\u3000]+", "", label).strip()
        label = re.sub(r"\s{2,}", " ", label)
    if label and label != title:
        return f"《{title}》{label}"
    if no:
        return f"《{title}》卷{no}"
    return f"《{title}》"


def do_search(con, terms, book=None, tier=2, limit=10, full=False, show=90):
    out = []
    for term in terms:
        qn = norm(term)
        if len(qn) >= 3 and not full:
            sql = """SELECT b.title, v.label, v.no, s.text, b.tier
                     FROM segs_fts f JOIN segs s ON s.id=f.rowid
                     JOIN books b ON b.id=s.book_id LEFT JOIN vols v ON v.id=s.vol_id
                     WHERE segs_fts MATCH ?"""
            params = ['"' + qn + '"']
            if book:
                sql += " AND b.title LIKE ?"
                params.append(f"%{book}%")
            sql += f" ORDER BY b.tier, {ORDER}, b.id LIMIT ?"
            params.append(limit)
            rows = con.execute(sql, params).fetchall()
        else:
            where = " WHERE s.text LIKE ?"
            params = [f"%{qn}%"]
            if book:
                where += " AND b.title LIKE ?"
                params.append(f"%{book}%")
            if not full:
                where += " AND b.tier<=?"
                params.append(tier)
            sql = ("""SELECT b.title, v.label, v.no, s.text, b.tier
                      FROM segs s JOIN books b ON b.id=s.book_id
                      LEFT JOIN vols v ON v.id=s.vol_id""" + where +
                   f" ORDER BY b.tier, {ORDER}, b.id LIMIT ?")
            params.append(limit)
            rows = con.execute(sql, params).fetchall()
        out.append((term, rows))
    return out


def _cands(con, qn, book=None, limit=60):
    sql = """SELECT b.title, v.label, v.no, s.text, b.id, s.id, s.vol_id, s.seq
             FROM segs_fts f JOIN segs s ON s.id=f.rowid
             JOIN books b ON b.id=s.book_id LEFT JOIN vols v ON v.id=s.vol_id
             WHERE segs_fts MATCH ?"""
    params = ['"' + qn + '"']
    if book:
        sql += " AND b.title LIKE ?"
        params.append(f"%{book}%")
    sql += f" ORDER BY b.tier, {ORDER}, b.id LIMIT ?"
    params.append(limit)
    return con.execute(sql, params).fetchall()


def do_verify(con, text, book=None, topk=3):
    """逐字回溯 + 溯源：找出最贴近的底本书目，并定位第几字起分歧"""
    qn = norm(text)
    if len(qn) < 4:
        return None
    lo, hi, L = 4, len(qn), 0
    while lo <= hi:                       # 二分找全局最长可命中前缀
        mid = (lo + hi) // 2
        if _cands(con, qn[:mid], book, 1):
            L, lo = mid, mid + 1
        else:
            hi = mid - 1
    if not L:
        return {"hit": False, "prefix": 0, "total": len(qn)}

    rows = _cands(con, qn[:L], book, 80)
    scored = []
    for title, label, no, seg, bid, sid, vid, seq in rows:
        # 卷末史论常跨多个 seg；把命中 seg 及其后相邻 seg 拼接后再比对
        sn = norm(seg)
        if vid is not None and seq is not None:
            more = [r[0] for r in con.execute(
                "SELECT text FROM segs WHERE vol_id=? AND seq>? AND seq<=? ORDER BY seq",
                (vid, seq, seq + 6))]
            if more:
                sn = norm(seg + "".join(more))
        pos = sn.find(qn[:L])
        if pos < 0:
            continue
        m = L
        while m < len(qn) and qn[:m + 1] in sn:
            m += 1
        scored.append((m, title, label, no, sn, pos))
    if not scored:
        return {"hit": False, "prefix": 0, "total": len(qn)}
    scored.sort(key=lambda x: (-x[0], x[1]))
    m, title, label, no, sn, pos = scored[0]

    window = sn[max(0, pos - 10): pos + m]
    base_tail = sn[pos + m: pos + m + 24]
    mine_tail = qn[m: m + 24]
    ops = []
    others = []
    seen = {title}
    for mm, tt, ll, nn, _, _ in scored[1:]:
        if tt not in seen:
            others.append((tt, mm))
            seen.add(tt)
        if len(others) >= topk:
            break
    return {"hit": True, "prefix": m, "total": len(qn), "complete": m == len(qn),
            "cite": citation((title, label, no)), "same": window,
            "base_tail": base_tail, "mine_tail": mine_tail,
            "ops": ops, "others": others}


def do_notes(con, kw, limit=10):
    qn = norm(kw)
    return con.execute(
        """SELECT b.title, v.label, n.cnt, n.text FROM notes n
           JOIN books b ON b.id=n.book_id LEFT JOIN vols v ON v.id=n.vol_id
           WHERE n.text LIKE ? LIMIT ?""", (f"%{kw}%", limit)).fetchall()


CN_NUM = {"〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9}


def _volno(s):
    s = s.strip().replace("卷", "")
    if s.isdigit():
        return str(int(s))
    total, num = 0, 0
    for c in s:
        if c in CN_NUM:
            num = CN_NUM[c]
        elif c == "十":
            total += (num or 1) * 10
            num = 0
        elif c == "百":
            total += (num or 1) * 100
            num = 0
        else:
            return None
    return str(total + num)


def do_ref(con, spec):
    """按「书名 卷次」取原文，用于把参考文献里的卷次变成可执行引用。"""
    m = re.match(r"[《]?([^》\s]+?)[》]?\s*[·\s]*[卷]?\s*(\S+)?$", spec.strip())
    if not m:
        return None
    title, vno = m.group(1), m.group(2)
    vno = _volno(vno) if vno else None
    sql = """
        SELECT b.id, b.title, b.tier, b.edition, v.no, v.label, v.nchar
          FROM vols v JOIN books b ON b.id = v.book_id
         WHERE b.title LIKE :t"""
    if vno:
        sql += " AND v.no = :n"
    # 精确书名优先，其次书名最短（避免「资治通鉴」命中「续资治通鉴」），再按 tier
    sql += " ORDER BY (b.title = :exact) DESC, LENGTH(b.title), b.tier, CAST(v.no AS INT) LIMIT 5"
    params = {"t": f"%{title}%", "exact": title}
    if vno:
        params["n"] = vno
    rows = con.execute(sql, params).fetchall()
    if not rows:
        return None
    bid, t, tier, ed, no, label, nchar = rows[0]
    segs = [r[0] for r in con.execute(
        "SELECT text FROM segs WHERE book_id=? AND vol_id=(SELECT id FROM vols WHERE book_id=? AND no=?) "
        "ORDER BY seq", (bid, bid, no))]
    return {"title": t, "tier": tier, "edition": ed or "—", "no": no, "label": label,
            "nchar": nchar, "segs": segs, "alt": rows[1:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("terms", nargs="*")
    ap.add_argument("--book")
    ap.add_argument("--tier", type=int, default=2)
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--show", type=int, default=90)
    ap.add_argument("--verify")
    ap.add_argument("--expect", help="引文声称的出处书名，用于校验署名是否错配")
    ap.add_argument("--notes")
    ap.add_argument("--full", action="store_true", help="含 tier3（方志/重复本）")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--ref", help='按「书名 卷次」取原文，如 "资治通鉴 198"、"旧唐书 3"')
    ap.add_argument("--head", type=int, default=6, help="--ref 模式下打印前 N 段")
    args = ap.parse_args()

    con = connect()

    if args.stats:
        for k, v in con.execute("SELECT k,v FROM meta"):
            print(f"  {k}: {v}")
        print("  --- 分层 ---")
        for r in con.execute("""SELECT tier, COUNT(*) n, SUM(nchar) c FROM books
                                GROUP BY tier ORDER BY tier"""):
            print(f"  tier{r[0]}: {r[1]} 部 {r[2]/1e8:.2f} 亿字")
        return

    if args.ref:
        r = do_ref(con, args.ref)
        if not r:
            print(f"✗ 未找到「{args.ref}」")
            return
        print(f"《{r['title']}》{r['label'] or ''}　T{r['tier']}　{r['nchar']} 字　{len(r['segs'])} 段")
        print(f"  版本：{r['edition']}")
        for i, t in enumerate(r["segs"][:args.head], 1):
            print(f"  [{i}] {RE_PUNC.sub('', t)[:120]}")
        if len(r["segs"]) > args.head:
            print(f"  … 余 {len(r['segs']) - args.head} 段未显示（--head 调整）")
        for alt in r["alt"]:
            print(f"  另见：{alt[1]} {alt[5] or ''}（T{alt[2]}）")
        return

    if args.verify:
        r = do_verify(con, args.verify, args.book)
        if not r or not r["hit"]:
            print("✗ 底本中未找到任何 ≥4 字的片段")
            return
        mark = "✓ 逐字一致" if r["complete"] else f"△ 前 {r['prefix']}/{r['total']} 字一致，其后分歧"
        print(f"{mark}   {r['cite']}")
        if args.expect and args.expect not in r["cite"]:
            print(f"  ⚠ 引文标《{args.expect}》，但逐字一致的底本是 {r['cite']}"
                  f"（与「{args.expect}」文字不符，疑出处错配）")
        if r["complete"]:
            print(f"  一致  …{r['same'][-40:]}")
        else:
            print(f"  一致  …{r['same'][-24:]}")
            print(f"  底本续 {r['base_tail'][:22]}")
            print(f"  引文续 {r['mine_tail'][:22]}")
        if r["others"]:
            print("  其他含此段的书（前缀一致字数）：" +
                  "、".join(f"{t} {m}" for t, m in r["others"]))
        return

    if args.notes:
        rows = do_notes(con, args.notes, args.limit)
        print(f"校勘记命中 {len(rows)} 条")
        for t, label, cnt, txt in rows:
            print(f"\n  《{t}》{label or ''} 校记{cnt}")
            print(f"    {txt[:200]}")
        return

    if not args.terms:
        ap.print_help()
        return

    for term, rows in do_search(con, args.terms, args.book, args.tier,
                                args.limit, args.full, args.show):
        print(f"\n■ 「{term}」  返回 {len(rows)}")
        for t, label, no, text, tier in rows:
            cite = citation((t, label, no))
            body = RE_PUNC.sub("", text)
            qn = norm(term)
            i = body.find(qn)
            if i < 0:
                s = body[:args.show]
            else:
                s = ("…" if i > 12 else "") + body[max(0, i - 12): i + len(qn) + args.show - 12]
            print(f"  [T{tier}] {cite}")
            print(f"        {s}")


if __name__ == "__main__":
    main()
