"""The APG corpus builder's HTML parsing, offline, on a small sample page."""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "build_apg_corpus.py"
spec = importlib.util.spec_from_file_location("build_apg_corpus", SCRIPT)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)

PAGE = """<!DOCTYPE html><html><head><title>x</title><script>var a = 1;</script></head>
<body><main>
  <h1>Widget Pattern</h1>
  <section id="about">
    <h2>About This Pattern</h2>
    <img alt="" src="widget.svg">
    <p>A <a href="#w">widget</a> is <q>useful</q>.</p>
  </section>
  <section id="keyboard_interaction">
    <h2>Keyboard Interaction</h2>
    <ul>
      <li><kbd>Space</kbd>: toggles.
        <ul><li>Nested: also <code>Enter</code>.</li></ul>
      </li>
    </ul>
    <div class="note"><h4>Note</h4><p>Be careful.</p></div>
  </section>
  <section>
    <h2>Long Section</h2>
    <section><h3>First Part</h3><p>{a}</p></section>
    <section><h3>Second Part</h3><p>{b}</p></section>
  </section>
</main></body></html>"""


def _passages():
    return builder.passages_for("widget", PAGE.format(a="alpha " * 150, b="beta " * 150))


def test_one_passage_per_section_with_ids_urls_and_titles():
    by_id = {p["id"]: p for p in _passages()}
    about = by_id["widget/about"]
    assert about["pattern_name"] == "Widget"
    assert about["section"] == "About This Pattern"
    assert about["url"] == "https://www.w3.org/WAI/ARIA/apg/patterns/widget/#about"
    assert about["text"] == 'A widget is "useful".'


def test_lists_keep_nesting_and_code_and_notes_are_marked():
    text = {p["id"]: p for p in _passages()}["widget/keyboard_interaction"]["text"]
    assert text.splitlines() == [
        "- Space: toggles.",
        "  - Nested: also `Enter`.",
        "Note:",
        "Be careful.",
    ]


def test_scripts_and_images_are_dropped():
    assert all("var a" not in p["text"] and ".svg" not in p["text"] for p in _passages())


def test_long_sections_split_at_subheadings_with_slug_ids():
    parts = [p for p in _passages() if p["section"] == "Long Section"]
    assert [p["id"] for p in parts] == ["widget/long_section-1", "widget/long_section-2"]
    assert parts[0]["text"].startswith("### First Part")
    assert parts[1]["text"].startswith("### Second Part")
