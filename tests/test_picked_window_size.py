import pytest
from PySide6.QtWidgets import QApplication

from studio import window_size_picker
from studio.model import Block, Flow, Game, Match, Step
from studio.page_games import GamePage
from studio.publish import game_to_flow_json, launch_to_json


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_pick_updates_both_sizes_existing_geometry_and_export(app, monkeypatch):
    step = Step(name="下一步", action="tap", match=Match(by="ocr", text="下一步",
                                                     region=[639, 547, 760, 590]))
    entry = {"block": "button", "overrides": {"skip": [[0, 0, 800, 600]]}}
    game = Game(key="g", width=800, height=600, blocks=[Block(key="button", steps=[step])],
                flows=[Flow(key="full", items=[entry])], active_flow="full")
    other = Game(key="other", width=800, height=600)
    page = GamePage()
    page.bind([game, other])
    monkeypatch.setattr(window_size_picker, "pick_client_size", lambda _: (816, 682))
    page.btn_pick_size.click()
    assert (page.f_w.value(), page.f_h.value()) == (816, 682)
    assert page.cbo_window_size.currentData() == "follow"
    assert step.match.region == [652, 622, 775, 671]
    assert entry["overrides"]["skip"] == [[0, 0, 816, 682]]
    assert (other.width, other.height) == (800, 600)
    page.btn_pick_size.click()
    assert step.match.region == [652, 622, 775, 671]
    assert game_to_flow_json(game)["game"]["height"] == 682
    assert launch_to_json(game)["launch"]["window_size"] == "follow"
    for result in (None, (1, 1)):
        monkeypatch.setattr(window_size_picker, "pick_client_size", lambda _, v=result: v)
        page.btn_pick_size.click()
        assert (game.width, game.height) == (816, 682) and game.launch.follow_window_size
    monkeypatch.setattr(window_size_picker, "pick_client_size", lambda _: (1280, 720))
    page.btn_pick_size.click()
    assert game.picked_point((100, 100), (640, 360)) == (200, 200)
    assert (game.width, game.height) == (1280, 720)
    page.cbo_window_size.setCurrentIndex(page.cbo_window_size.findData([1280, 720]))
    assert not game.launch.follow_window_size
    assert launch_to_json(game)["launch"]["window_size"] == [1280, 720]
    page.deleteLater()


def test_nested_steps_and_fragments_have_the_same_scale():
    inner = Step(action="swipe", from_point=[20, 30], to_point=[200, 300], offset=[-10, 20],
                 when=Match(by="ocr", text="ready", region=[10, 20, 30, 40]))
    override = {"steps": {"1": {"masks": [[10, 20, 30, 40]]}}}
    game = Game(width=800, height=600, steps=[Step(action="branch", then_steps=[inner])],
                fragments={"f": [{"block": "b", "overrides": override}]})
    game.rescale(1200, 1200)
    assert inner.from_point == [30, 60] and inner.to_point == [300, 600]
    assert inner.offset == [-15, 40] and inner.when.region == [15, 40, 45, 80]
    assert override["steps"]["1"]["masks"] == [[15, 40, 45, 80]]
