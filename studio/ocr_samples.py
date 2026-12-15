"""Local workspace samples used by the OCR field editor."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage


@dataclass
class Sample:
    image: QImage
    label: str
    reference_only: bool = False
    cell: tuple[int, int] = (0, 0)


def source_key(source):
    return ";".join(p.strip().replace("\\", "/") for p in source.replace("；", ";").split(";") if p.strip())


def database_path(workspace):
    workspace = Path(workspace)
    return workspace.with_name(workspace.name + ".ocr-samples.sqlite3")


def load_sample(path, game, source, field):
    if not path or not path.is_file():
        return None
    source = source_key(source)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("""
            SELECT s.png,s.label,s.reference_only,c.row_num,c.col_num
            FROM samples s LEFT JOIN cells c ON c.game=s.game AND c.source=s.source AND c.field=?
            WHERE s.game=? AND s.source=?
        """, (field, game, source)).fetchone()
    if row:
        image = QImage.fromData(row[0], "PNG")
        if not image.isNull():
            return Sample(image, row[1], bool(row[2]), (row[3] or 0, row[4] or 0))
    return None


def save_sample(path, game, source, field, sample):
    source = source_key(source)
    if not source:
        return
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    if not sample.image.save(buffer, "PNG"):
        raise OSError("样图无法编码为 PNG")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS samples
                      (game TEXT, source TEXT, label TEXT, reference_only INTEGER, png BLOB,
                       PRIMARY KEY(game, source))""")
        db.execute("""CREATE TABLE IF NOT EXISTS cells
                      (game TEXT, source TEXT, field TEXT, row_num INTEGER, col_num INTEGER,
                       PRIMARY KEY(game, source, field))""")
        db.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?)",
                   (game, source, sample.label, int(sample.reference_only), bytes(buffer.data())))
        db.execute("INSERT OR REPLACE INTO cells VALUES (?,?,?,?,?)", (game, source, field, *sample.cell))
