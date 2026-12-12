"""Ship plain module functions into a sandbox job body.

Job programs run after the runner's PRELUDE, so they cannot import this
package. ``embed`` copies the source of named stdlib-only functions and the
values of literal constants into one block of code. The same functions stay
importable here, so offline tests exercise exactly the code a sandbox runs.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from typing import Any, Callable, Iterable, Mapping


def embed(imports: str, constants: Mapping[str, Any], functions: Iterable[Callable]) -> str:
    """Return Python source: imports, ``NAME = literal`` lines, then each function's source."""
    lines = [textwrap.dedent(imports).strip(), ""]
    for name, value in constants.items():
        text = repr(value)
        if ast.literal_eval(text) != value:  # only plain literals survive the copy unchanged
            raise ValueError(f"constant {name} is not a plain literal")
        lines.append(f"{name} = {text}")
    for function in functions:
        source = textwrap.dedent(inspect.getsource(function))
        if source.lstrip().startswith("@"):
            raise ValueError(f"{function.__name__} must not be decorated to be embedded")
        lines.extend(["", "", source.rstrip()])
    return "\n".join(lines) + "\n"
