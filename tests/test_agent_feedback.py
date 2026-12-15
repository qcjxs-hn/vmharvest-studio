import json
from types import SimpleNamespace as NS

from studio.agent_feedback import default_inbox, draft, inbox_entries, suggestions


def test_popup_inbox_is_game_scoped_and_rescales(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    folder = default_inbox().parent / "popup-inbox"
    folder.mkdir(parents=True)
    doc = dict(game="demo", stamp=1, width=800, height=600,
               blocks=[["普通公告内容", 250, 180, 360, 220], ["关闭", 380, 420, 420, 450]])
    (folder / ("a"*64 + ".json")).write_text(json.dumps(doc))
    assert not inbox_entries("different")
    (_, entry), = inbox_entries("demo")
    result = draft(entry, NS(width=1600, height=900), 0, 1)
    assert result["match"]["region"] == [500,270,720,330]
    assert result["tap_region"] == [760,630,840,675]
    assert draft(entry, NS(width=800,height=600), 0, -1)["tap_region"] is None


def test_suggestions_follow_instances_not_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    folder = default_inbox()
    folder.mkdir(parents=True)
    report = dict(schema="vmharvest.block-stats.v1", game="demo", blocks=[
        dict(flow="full", instance="b", failed=3), dict(flow="other", instance="b", failed=2)])
    (folder/"old.json").write_text(json.dumps(report))
    flow = NS(key="full", run_order=lambda: [{"id":"a"}, {"id":"b"}])
    advice = suggestions(NS(key="demo", dismiss=[]), flow)
    assert len(advice) == 1 and "第 2 块" in advice[0] and "3 次" in advice[0]
