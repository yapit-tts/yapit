import dataclasses
import json
import time
from pathlib import Path

import pytest

from yapit.gateway.scheme import read_scheme

READINGS = json.loads((Path(__file__).parents[2] / "fixtures" / "scheme_readings.json").read_text())


@pytest.mark.parametrize("case", READINGS, ids=lambda case: case["name"])
def test_text_is_read_as_the_settings_box_reads_it(case):
    assert dataclasses.asdict(read_scheme(case["text"])) == case["reading"]


@pytest.mark.parametrize("text", [" " * 1_000_000, "background:" * 100_000])
def test_text_over_the_limit_is_refused(text):
    reading = read_scheme(text)
    assert reading.scheme is None
    assert reading.refused == ["This text is longer than 10,000 characters. Answer with the scheme alone."]


@pytest.mark.parametrize("piece", ["/*", "mode ", "mode:", "text:rgb(", "text:" + "1" * 190, "-", " ", "text:#1 "])
def test_no_text_holds_the_server_up(piece):
    began = time.perf_counter()
    read_scheme((piece * 10_000)[:10_000])
    assert time.perf_counter() - began < 0.5
