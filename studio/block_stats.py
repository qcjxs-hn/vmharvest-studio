"""Import immutable agent reports once and query the same rows for the UI and exports."""
import csv
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile


COUNTERS = ("success", "failed", "skipped", "cancelled")
HEADINGS = ("所属流程", "积木实例", "积木类型", "名称", "访问次数", "成功", "失败", "跳过",
            "取消", "成功率 (%)", "平均耗时 (ms)")
RUN_HEADERS = ("开始时间", "入口流程", "结果", "耗时 (ms)", "采集端版本", "运行编号")
STATUS = {"success": "成功", "failed": "失败", "cancelled": "取消"}
RUN_ID = re.compile(r"[0-9a-f]{32}")


def default_inbox():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "vmharvest" / "block-stats"


def connect(path):
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path if path is not None else ":memory:", timeout=10)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, game TEXT, flow TEXT, started INTEGER, status TEXT, ms INTEGER, agent TEXT);
        CREATE INDEX IF NOT EXISTS run_filter ON runs(game,flow,started);
        CREATE TABLE IF NOT EXISTS blocks (
            run TEXT, flow TEXT, instance TEXT, block TEXT, label TEXT, success INTEGER,
            failed INTEGER, skipped INTEGER, cancelled INTEGER, ms INTEGER,
            PRIMARY KEY(run,flow,instance,block));
    """)
    return db


def _string(obj, key):
    value = obj[key]
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError(key)
    return value


def _count(obj, key):
    value = obj[key]
    if type(value) is not int or not 0 <= value <= 10**12:
        raise ValueError(key)
    return value


def import_report(db, doc, ident):
    if (doc["schema"] != "vmharvest.block-stats.v1" or doc["id"] != ident
            or not RUN_ID.fullmatch(ident) or doc["status"] not in STATUS):
        raise ValueError("报告格式无效")
    stamp = datetime.fromisoformat(_string(doc, "started"))
    if stamp.tzinfo is None:
        raise ValueError("运行时间缺少时区")
    rows = doc["blocks"]
    if not isinstance(rows, list):
        raise ValueError("积木列表无效")
    with db:
        inserted = db.execute("INSERT OR IGNORE INTO runs VALUES (?,?,?,?,?,?,?)",
            (ident, _string(doc, "game"), _string(doc, "flow"), int(stamp.timestamp()),
             doc["status"], _count(doc, "ms"), _string(doc, "agent"))).rowcount
        if inserted:
            db.executemany("INSERT INTO blocks VALUES (?,?,?,?,?,?,?,?,?,?)", (
                (ident, *(_string(row, k) for k in ("flow", "instance", "block", "label")),
                 *(_count(row, k) for k in (*COUNTERS, "ms"))) for row in rows))


def ingest(db, directory):
    invalid = 0
    if not directory.exists() and directory == default_inbox():
        return invalid
    known = {row[0] for row in db.execute("SELECT id FROM runs")}
    for path in directory.iterdir():
        if path.suffix != ".json" or not RUN_ID.fullmatch(path.stem) or path.stem in known:
            continue
        try:
            if path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("报告过大")
            import_report(db, json.loads(path.read_bytes()), path.stem)
        except (ValueError, TypeError, KeyError, OverflowError, OSError, sqlite3.IntegrityError):
            invalid += 1
    return invalid


def snapshot(db, game, flow="", since=0):
    params = [game, since]
    where = "WHERE r.game=? AND r.started>=?"
    flows = [r[0] for r in db.execute(f"SELECT DISTINCT r.flow FROM runs r {where} ORDER BY r.flow", params)]
    if flow:
        where += " AND r.flow=?"
        params.append(flow)
    runs = db.execute(f"""SELECT r.started,r.flow,r.status,r.ms,r.agent,r.id
                         FROM runs r {where} ORDER BY r.started DESC,r.id""", params).fetchall()
    raw = db.execute(f"""SELECT b.flow,b.instance,b.block,
                        SUM(b.success),SUM(b.failed),SUM(b.skipped),SUM(b.cancelled),SUM(b.ms)
                        FROM blocks b JOIN runs r ON r.id=b.run {where}
                        GROUP BY b.flow,b.instance,b.block
                        ORDER BY SUM(b.failed) DESC,b.flow,b.instance,b.block""", params)
    # Use the most recent label after an author renames an instance.
    labels = {(f,i,k): label for f,i,k,label in db.execute(f"""
        SELECT b.flow,b.instance,b.block,b.label FROM blocks b JOIN runs r ON r.id=b.run
        {where} ORDER BY r.started,r.id""", params)}
    blocks = []
    for f, i, k, ok, fail, skip, cancel, ms in raw:
        visits = ok + fail + skip + cancel
        blocks.append((f, i, k, labels[f,i,k], visits, ok, fail, skip, cancel,
            round(100 * ok / (ok + fail), 2) if ok + fail else None,
            round(ms / visits, 1) if visits else None))
    return flows, runs, blocks


def local_time(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone().isoformat(timespec="seconds")


def html_report(game, flow, since, runs, blocks):
    def table(headers, rows):
        head = "".join(f"<th>{escape(h)}</th>" for h in headers)
        body = []
        for row in rows:
            cells = "".join("<td>" + escape(str(v) if v is not None else "—") + "</td>" for v in row)
            body.append(f"<tr>{cells}</tr>")
        return "<div><table><thead><tr>" + head + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>"

    summary = " · ".join(f"{label} {sum(run[2] == code for run in runs)}"
                          for code, label in STATUS.items())
    period = f"自 {local_time(since)} 起" if since else "全部时间"
    records = [(local_time(t), f, STATUS[s], ms, a, i) for t,f,s,ms,a,i in runs]
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>积木执行数据看板</title>
<style>
body{{font:15px/1.6 system-ui,sans-serif;margin:3vw;color:#182735;background:#f8fafc}}
h1,h2{{line-height:1.25}} section{{padding:1em 0}} div{{overflow-x:auto}} table{{width:100%;border-collapse:collapse;background:white}}
th,td{{text-align:left;border-bottom:1px solid #d3dce5;padding:6px 10px;white-space:nowrap}}
th{{background:#e6eef6}} @media print{{body{{margin:0;font-size:10px}}div{{overflow:visible}}td,th{{white-space:normal}}}}
</style><h1>积木执行数据看板</h1><p>{escape(game)} · {escape(flow or "全部流程")} · {escape(period)}</p>
<p>流程运行 {len(runs)} 次 · {summary} · 积木访问 {sum(row[4] for row in blocks)} 次</p>
<section><h2>积木统计</h2>{table(HEADINGS, blocks)}<p>成功率按成功次数除以成功与失败次数的合计计算。</p></section>
<section><h2>运行记录</h2>{table(RUN_HEADERS, records)}</section></html>"""


def write_export(path, kind, game, flow, since, runs, blocks):
    path = Path(path)
    # A network disconnect or a full disk must not truncate an existing export.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        if kind == "csv":
            def cell(value):
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    return "'" + value
                return value
            with staged.open("w", encoding="utf-8-sig", newline="") as dest:
                writer = csv.writer(dest)
                writer.writerow(("游戏", "入口流程筛选", *HEADINGS))
                for row in blocks:
                    writer.writerow(cell(x) for x in (game, flow or "全部", *row))
        elif kind == "html":
            staged.write_text(html_report(game, flow, since, runs, blocks), encoding="utf-8")
        elif kind == "json":
            data = {"游戏": game, "入口流程筛选": flow or "全部", "统计起始": local_time(since) if since else None,
                    "积木统计": [dict(zip(HEADINGS, row)) for row in blocks],
                    "运行记录": [dict(zip(RUN_HEADERS, (local_time(t), f, STATUS[s], ms, a, i)))
                             for t, f, s, ms, a, i in runs]}
            staged.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            raise ValueError("未知导出格式")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
