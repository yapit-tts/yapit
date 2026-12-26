"""How a billing period splits into allowance months, against dates read off a calendar."""

from datetime import UTC, datetime

import pytest

from yapit.gateway.allowance import allowance_months


def split(start: str, end: str) -> list[str]:
    """The day each month starts, and the day the last one ends."""
    months = allowance_months(*(datetime.fromisoformat(day).replace(tzinfo=UTC) for day in (start, end)))
    assert [month.end for month in months[:-1]] == [month.start for month in months[1:]]
    return [f"{day:%Y-%m-%d}" for day in [*(month.start for month in months), months[-1].end]]


@pytest.mark.parametrize(
    "days",
    [
        (
            "2027-01-31 2027-02-28 2027-03-31 2027-04-30 2027-05-31 2027-06-30 2027-07-31 "
            "2027-08-31 2027-09-30 2027-10-31 2027-11-30 2027-12-31 2028-01-31"
        ),
        (
            "2027-08-31 2027-09-30 2027-10-31 2027-11-30 2027-12-31 2028-01-31 2028-02-29 "
            "2028-03-31 2028-04-30 2028-05-31 2028-06-30 2028-07-31 2028-08-31"
        ),
        (
            "2028-02-29 2028-03-29 2028-04-29 2028-05-29 2028-06-29 2028-07-29 2028-08-29 "
            "2028-09-29 2028-10-29 2028-11-29 2028-12-29 2029-01-29 2029-02-28"
        ),
        # begun on 29 February 2028, so its fourth year ends on one again
        (
            "2031-02-28 2031-03-28 2031-04-28 2031-05-28 2031-06-28 2031-07-28 2031-08-28 "
            "2031-09-28 2031-10-28 2031-11-28 2031-12-28 2032-01-28 2032-02-29"
        ),
    ],
    ids=["begun on the 31st", "through a leap February", "begun on a leap day", "ending on a leap day"],
)
def test_a_year_is_twelve_months_counted_from_its_start(days):
    first, *_, last = days.split()
    assert split(first, last) == days.split()


@pytest.mark.parametrize(
    "start, end",
    [
        ("2027-01-31", "2027-02-28"),
        ("2027-02-28", "2027-03-31"),  # billed on the 31st
        ("2027-04-30", "2027-05-31"),
        ("2027-01-30", "2027-02-02"),  # a trial
    ],
)
def test_a_monthly_period_and_a_trial_are_one_month(start, end):
    assert split(start, end) == [start, end]
