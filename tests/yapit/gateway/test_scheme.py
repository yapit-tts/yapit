import dataclasses
import json
import timeit
from pathlib import Path

import pytest

from yapit.gateway.scheme import read_scheme

READINGS = json.loads((Path(__file__).parents[2] / "fixtures" / "scheme_readings.json").read_text())


@pytest.mark.parametrize("case", READINGS, ids=lambda case: case["name"])
def test_text_is_read_as_the_settings_box_reads_it(case):
    assert dataclasses.asdict(read_scheme(case["text"])) == case["reading"]


def test_text_over_the_limit_is_refused():
    reading = read_scheme("background:" * 100_000)
    assert reading.scheme is None
    assert reading.refused == ["This text is longer than 10,000 characters. Answer with the scheme alone."]


@pytest.mark.parametrize("piece", ["/* ", "mode ", "mode:", "text:rgb(", "text:" + "1" * 190, "-", " ", "text:#1 "])
def test_no_text_holds_the_server_up(piece):
    text = (piece * 10_000)[:10_000]
    assert min(timeit.repeat(lambda: read_scheme(text), number=1, repeat=3)) < 0.05
