import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication
from studio.advanced_presets import RECIPES
from studio.glyph_archive import decrypt, encrypt
from studio.model import Game, Step
from studio.presets import install_presets
from studio.screen_query_editor import ScreenQueryDialog


def test_library_edit_export_and_reopen():
    app = QApplication.instance() or QApplication([])
    game = Game(key="screen", width=1600, height=900)
    keys = ["screen_query", "window_control", "frame_export"]
    install_presets(game, keys=keys)
    for key in keys:
        step = game.block_by_key(key).steps[0]
        assert Step.from_dict(step.as_dict()).options == RECIPES[key].defaults
    dlg = ScreenQueryDialog(game, RECIPES["screen_query"].defaults)
    dlg.mode.setCurrentIndex(dlg.mode.findData("points"))
    dlg.colors.setText("20.30.20-0.0.20")
    dlg.add_offset(-10, 3, "987654-010101|330000")
    dlg.save()
    step = game.block_by_key("screen_query").steps[0]
    step.options = dlg.result_options
    parsed = Step.from_dict(step.as_dict()).options
    assert parsed["reference"] == [1600, 900]
    reopened = ScreenQueryDialog(game, parsed)
    assert reopened.values() == parsed
    assert reopened.offsets.item(0, 0).text() == "-10"
    reopened.mode.setCurrentIndex(reopened.mode.findData("glyphs"))
    reopened.add_bank(dict(name="自建", data="F11$L$0.0.6$4"))
    reopened.ocr_colors.setText("FFFFFF")
    assert reopened.values()["banks"] == [dict(name="自建", data="F11$L$0.0.6$4")]
    reopened.close()


def test_encrypted_dictionary_exchange():
    text = "F11$字$0.0.6$4"
    payload = encrypt(text, "test-password")
    assert text.encode() not in payload and decrypt(payload, "test-password") == text
    with pytest.raises(ValueError):
        decrypt(payload, "wrong")
    with pytest.raises(ValueError):
        decrypt(payload[:-1] + bytes([payload[-1] ^ 1]), "test-password")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "gb18030"])
def test_legacy_bank_decoding(encoding):
    from studio.glyph_import import decode_bank

    data = "FFFFFC$甲$0.0.42$21\r\n"
    assert decode_bank(data.encode(encoding))[0] == data


def test_import_preview_keeps_layout_through_save_and_learning():
    from studio.glyph_import import GlyphImportDialog, recorded_text
    from studio.screen_query_editor import query_engine

    app = QApplication.instance() or QApplication([])
    engine = query_engine()
    row = "FFFFFC$l$0.0.42$21"
    dlg = GlyphImportDialog(engine, "旧库", row, "UTF-8")
    assert dlg.format_box.count() == 1 and not dlg.preview.pixmap().isNull()
    bank = dlg.bank()
    assert bank["layout"] == "legacy11"
    assert (engine.glyphs(recorded_text(bank))[0][1] == engine.glyphs(row, "legacy11")[0][1]).all()
    studio = ScreenQueryDialog(Game(key="test"), RECIPES["screen_query"].defaults)
    studio.mode.setCurrentIndex(studio.mode.findData("glyphs"))
    studio.ocr_colors.setText("FFFFFF")
    studio.add_bank(bank)
    assert studio.values()["banks"] == [bank]
    ambiguous = GlyphImportDialog(engine, "示例", "FC0$字$0.0$4", "UTF-8")
    assert ambiguous.format_box.count() == 2
    assert "layout" not in ambiguous.bank()
    ambiguous.format_box.setCurrentIndex(ambiguous.format_box.findData("legacy11"))
    assert ambiguous.bank()["layout"] == "legacy11"
    with pytest.raises(ValueError, match="第 2 行"):
        GlyphImportDialog(engine, "坏文件", row + "\ninvalid", "UTF-8")
