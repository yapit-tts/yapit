"""What the extraction prompt says about the figures YOLO found on a page, and where they end up in its text."""

import pytest

from yapit.gateway.document.figures import build_figure_prompt, substitute_image_placeholders

from ..yolo_stand_in import figure


@pytest.mark.parametrize(
    ("bbox", "width_pct", "hint"),
    [
        ((0.0, 0.0, 0.3, 0.2), 30, "small, top-left"),
        ((0.3, 0.4, 0.7, 0.6), 41, "medium, middle-center"),
        ((0.6, 0.8, 1.0, 1.0), 71, "large, bottom-right"),
    ],
)
def test_the_prompt_tells_a_figures_size_and_place(bbox, width_pct, hint):
    prompt = build_figure_prompt("Extract.", [figure(bbox=bbox, width_pct=width_pct)])

    assert prompt.startswith("Extract.\n\nThis page contains 1 figure(s).")
    assert f"  - Figure 1: {hint}\n" in prompt


def test_the_prompt_for_a_page_without_figures_asks_for_none():
    assert "No figures detected on this page" in build_figure_prompt("Extract.", [])


@pytest.mark.parametrize(
    ("text", "urls", "expected"),
    [
        (
            "![A](detected-image)<yap-cap>Cap</yap-cap> and ![](detected-image)",
            ["/1", "/2"],
            "![A](/1)<yap-cap>Cap</yap-cap> and ![](/2)",
        ),
        ("![A](detected-image)![B](detected-image)", ["/1"], "![A](/1)"),
        ("Text", ["/1", "/2"], "Text\n\n![](/1)\n\n![](/2)"),
    ],
    ids=["one each", "more asked for than found", "found but not placed"],
)
def test_figures_take_their_places_in_the_text(text, urls, expected):
    assert substitute_image_placeholders(text, urls) == expected
