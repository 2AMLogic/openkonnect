"""What PLC-01 reads from the captured board text: footprint refs and the outline's shape.

kicad-tools reports placement problems by footprint ref, and checks containment
against the bounding box of the Edge.Cuts outline. Both are read from the same
text as the snapshot, so a later edit in the editor cannot disagree with it.
"""

from __future__ import annotations

import re
from collections import Counter

from ..kicad_text import tokens

_SHAPES = {"line", "arc", "circle", "rect", "poly", "curve", "bezier"}


def parse_board(text: str) -> list:
    """The board's s-expression as nested lists of verbatim tokens."""
    stack: list[list] = [[]]
    for token in tokens(text):
        if token == "(":
            stack.append([])
        elif token == ")":
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(token)
    return stack[0][0]


def _string(token: str) -> str:
    return re.sub(r"\\(.)", r"\1", token[1:-1]) if token.startswith('"') else token


def _children(node: list, *heads: str) -> list[list]:
    return [c for c in node if isinstance(c, list) and c and c[0] in heads]


def _reference(footprint: list) -> str | None:
    # KiCad 8 and later write a property; older files write an fp_text.
    for head, key in (("property", "Reference"), ("fp_text", "reference")):
        for item in _children(footprint, head):
            if len(item) > 2 and _string(item[1]) == key:
                return _string(item[2])
    return None


def reference_counts(board: list) -> Counter[str]:
    """How many footprints carry each ref."""
    refs = (_reference(fp) for fp in _children(board, "footprint"))
    return Counter(ref for ref in refs if ref is not None)


def _on_edge(node: list) -> bool:
    return any(_string(layer[1]) == "Edge.Cuts" for layer in _children(node, "layer"))


def _edge_shapes(board: list) -> list[list]:
    """Edge.Cuts shapes, both board-level and footprint-owned."""
    owners = [("gr_", board), *(("fp_", fp) for fp in _children(board, "footprint"))]
    return [
        shape
        for prefix, owner in owners
        for shape in _children(owner, *(prefix + kind for kind in _SHAPES))
        if _on_edge(shape)
    ]


def _point(shape: list, name: str) -> tuple[float, float]:
    (node,) = _children(shape, name)
    return float(node[1]), float(node[2])


def is_single_rectangle(board: list) -> bool:
    """Whether the outline is one axis-aligned rectangle, so its bounding box is exact."""
    shapes = _edge_shapes(board)
    if len(shapes) == 1 and shapes[0][0] == "gr_rect":
        (x0, y0), (x1, y1) = _point(shapes[0], "start"), _point(shapes[0], "end")
        return x0 != x1 and y0 != y1 and not _children(shapes[0], "radius")
    if len(shapes) != 4 or any(shape[0] != "gr_line" for shape in shapes):
        return False
    sides = {frozenset((_point(s, "start"), _point(s, "end"))) for s in shapes}
    points = [point for side in sides for point in side]
    if not points:
        return False
    xs, ys = sorted({x for x, _ in points}), sorted({y for _, y in points})
    if len(xs) != 2 or len(ys) != 2:
        return False
    corners = [(xs[0], ys[0]), (xs[1], ys[0]), (xs[1], ys[1]), (xs[0], ys[1])]
    return sides == {frozenset((corners[i - 1], corners[i])) for i in range(4)}
