"""Source validation shared by Studio and the PC Agent."""
from __future__ import annotations

import ast

DEFAULT_PYTHON_SOURCE = '''def run(ctx):
    # ctx.output_dir 是本单的目录；ctx.shot 会立即登记一张业务图。
    ctx.shot("overview.png")
'''
MAX_SOURCE_BYTES = 64 * 1024


class PythonFlowError(ValueError):
    pass


def validate_python_source(source: str, name: str) -> None:
    if not isinstance(source, str) or len(source) > MAX_SOURCE_BYTES:
        raise PythonFlowError(f"{name} 源码必须是 64 KiB 以内的 UTF-8 文本")
    source = source.removeprefix("\ufeff")
    try:
        if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise PythonFlowError(f"{name} 源码超过 64 KiB")
        tree = ast.parse(source, filename=name, mode="exec")
        if not tree.body:
            raise PythonFlowError(f"{name} 尚未编写采集流程")
        # Also catch contextual errors such as a top-level return. Never run it here.
        compile(tree, name, "exec", dont_inherit=True)
    except SyntaxError as error:
        raise PythonFlowError(f"{name} 第 {error.lineno} 行：{error.msg}") from None
    except (UnicodeError, RecursionError) as error:
        raise PythonFlowError(f"{name} 源码无效：{error}") from None
