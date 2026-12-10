"""SVG path data parsing used by illustrator_path_import_svg."""
import pytest

from illustrator_mcp.svgd import parse_svg_d


def test_polyline_closed():
    ir = parse_svg_d("M 10 10 L 110 10 L 110 60 Z")
    assert ir["points"] == [[10.0, 10.0], [110.0, 10.0], [110.0, 60.0]]
    assert ir["closed"] is True


def test_relative_commands():
    ir = parse_svg_d("m 0 0 l 10 0 l 0 10")
    assert ir["points"][-1] == [10.0, 10.0]
    assert ir["closed"] is False


def test_cubic_keeps_handles():
    ir = parse_svg_d("M 0 0 C 10 0 20 10 20 20")
    assert any(h["out"] for h in ir["handles"]) or any(h["in"] for h in ir["handles"])


def test_arc_becomes_cubics():
    ir = parse_svg_d("M 0 0 A 10 10 0 0 1 20 0")
    assert len(ir["points"]) >= 2


def test_garbage_is_rejected():
    with pytest.raises(Exception):
        parse_svg_d("M 10 banana")
