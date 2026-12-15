"""Studio validation and preview use the agent's image processor."""
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def processor():
    try:
        from vmharvest import redaction
    except ModuleNotFoundError as exc:
        if exc.name != "vmharvest":
            raise
        import importlib.util
        path = Path(__file__).resolve().parents[2] / "vmharvest" / "vmharvest" / "redaction.py"
        spec = importlib.util.spec_from_file_location("vmharvest_redaction", path)
        redaction = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(redaction)
    return redaction


def validate_game(game):
    ref = (game.width, game.height)
    if game.redaction != {}:
        processor().validate(game.redaction, ref, shared=True)
    for items in [*(flow.items for flow in game.flows), *game.fragments.values()]:
        for item in items:
            if isinstance(item, dict) and "redaction" in item:
                processor().validate(item["redaction"], ref)
