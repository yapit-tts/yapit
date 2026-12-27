import dataclasses
import json
import time
import timeit
from pathlib import Path

import pytest

from yapit.gateway.scheme import MAX_TEXT_LENGTH, read_scheme

READINGS = json.loads((Path(__file__).parents[2] / "fixtures" / "scheme_readings.json").read_text())


@pytest.mark.parametrize("case", READINGS, ids=lambda case: case["name"])
def test_text_is_read_as_the_settings_box_reads_it(case):
    assert dataclasses.asdict(read_scheme(case["text"])) == case["reading"]


def test_text_over_the_limit_is_refused():
    reading = read_scheme("background:" * 100_000)
    assert reading.scheme is None
    assert reading.refused == ["This text is longer than 10,000 characters. Answer with the scheme alone."]


@pytest.mark.parametrize("piece", ["/* ", "mode ", "mode:", "text:rgb(", "text:" + "1" * 190, "-", " ", "text:#1 "])
def test_time_grows_no_faster_than_the_text(piece):
    text = (piece * MAX_TEXT_LENGTH)[:MAX_TEXT_LENGTH]

    def cost(part):
        return min(timeit.repeat(lambda: read_scheme(part), number=3, repeat=5, timer=time.process_time))

    # Four times the text costs about 4 times as much, and 16 times where a search is quadratic.
    assert cost(text) < 9 * cost(text[: MAX_TEXT_LENGTH // 4])
