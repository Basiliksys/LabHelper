import time

from labdefense.context_loader import ContextLoader


def test_line_numbering_1_to_1(tmp_path):
    f = tmp_path / "sample.py"
    raw = "\n# comment\ndef foo():\n    return 1\n"
    f.write_text(raw, encoding="utf-8")

    cl = ContextLoader(lab_dir=str(tmp_path))
    ctx = cl.reload()
    assert "1: \n2: # comment\n3: def foo():\n4:     return 1" in ctx
    assert cl.total_lines == 4
    assert "4 рядків" in cl.get_summary()


def test_html_preserves_line_numbers_across_style_and_svg():
    cl = ContextLoader()
    sample_html = (
        "\n<!DOCTYPE html>\n<html>\n<head>\n<style>\nbody { color: red; }\n"
        "</style><link rel='stylesheet'>\n<svg width='10'><rect/></svg>\n"
        "</head>\n<body>\n<h1>Hello</h1>\n</body>\n</html>"
    )
    out = cl._format_with_line_numbers(sample_html, ".html")
    lines_map = {int(l.split(": ", 1)[0]): l.split(": ", 1)[1] for l in out.splitlines()}
    assert lines_map[2] == "<!DOCTYPE html>"
    assert lines_map[7] == "<link rel='stylesheet'>"
    assert lines_map[9] == "</head>"
    assert lines_map[11] == "<h1>Hello</h1>"


def test_refresh_if_changed_detects_edits(tmp_path):
    f = tmp_path / "app.py"
    f.write_text("a = 1\nb = 2\n", encoding="utf-8")

    cl = ContextLoader(lab_dir=str(tmp_path))
    cl.reload()
    assert cl.total_lines == 2
    assert cl.refresh_if_changed() is False

    time.sleep(0.02)
    f.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    assert cl.refresh_if_changed() is True
    assert cl.total_lines == 3
    assert "3: c = 3" in cl.cached_context
