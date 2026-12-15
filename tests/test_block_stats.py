import csv
import json
from contextlib import closing

from studio import block_stats as stats


def test_dashboard_headers_cover_viewport_after_refresh_and_resize(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from studio.page_stats import StatsPage

    app = QApplication.instance() or QApplication([])
    for headers in (stats.HEADINGS, stats.RUN_HEADERS):
        table = StatsPage.table(headers)
        try:
            table.show()
            for width, rows in ((1400, []), (520, [headers]), (1400, [headers])):
                table.resize(width, 320)
                StatsPage.fill(table, rows)
                app.processEvents()
                header = table.horizontalHeader()
                assert header.logicalIndexAt(header.viewport().width() - 1) >= 0
                if width == 1400:
                    assert header.length() == header.viewport().width()
        finally:
            table.close()


def test_reimport_filter_instances_empty_rates_and_exports(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    row = dict(flow="full", instance="a", block="menu", label="=example",
               success=3, failed=1, skipped=2, cancelled=0, ms=123)
    doc = dict(schema="vmharvest.block-stats.v1", id="a"*32, game="demo", flow="full",
        started="2026-12-09T09:00:00+00:00", status="failed", ms=321, agent="test",
        blocks=[row, dict(row, instance="b", success=0, failed=0)])
    for d in [doc, dict(doc, id="b"*32, flow="other"), dict(doc, id="c"*32, game="other")]:
        (inbox / (d["id"]+".json")).write_text(json.dumps(d))
    bad = dict(doc, id="d"*32, blocks=[row, dict(row, success=-1)])
    (inbox / (bad["id"]+".json")).write_text(json.dumps(bad))
    with closing(stats.connect(tmp_path / "db")) as db:
        assert stats.ingest(db, inbox) == stats.ingest(db, inbox) == 1
        flows, runs, rows = stats.snapshot(db, "demo", "full")
        assert flows == ["full", "other"]
        assert len(runs) == 1 and len(rows) == 2
        assert rows[0][4:] == (6, 3, 1, 2, 0, 75.0, 20.5)
        assert rows[1][9] is None
        assert not stats.snapshot(db, "demo", since=2_000_000_000)[1]
    for kind in ("csv", "json", "html"):
        stats.write_export(tmp_path / kind, kind, "demo", "full", 0, runs, rows)
    with (tmp_path / "csv").open(encoding="utf-8-sig", newline="") as f:
        records = list(csv.DictReader(f))
    assert records[0]["名称"] == "'=example"
    assert records[0]["成功率 (%)"] == "75.0"
    assert json.loads((tmp_path / "json").read_text(encoding="utf8"))["运行记录"][0]["运行编号"] == doc["id"]
    html = (tmp_path / "html").read_text(encoding="utf8")
    assert doc["id"] in html and "75.0" in html and "流程运行 1 次" in html
