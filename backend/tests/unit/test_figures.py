import pytest

from app.ai.figures import unsupported_figures

RESULT = '{"total": "18540.98", "rows": [{"debit": "1250000.50"}], "number": "INV/2026/00010"}'


@pytest.mark.parametrize(
    "answer",
    [
        "The balance is 18,540.98 USD.",
        "The balance is -18540.98 USD, rounded 18,541.",
        "Debit: Rs. 12,50,000.50",  # South Asian grouping
        "INV/2026/00010 is 15 days late, due 2026-11-05, in 2026.",
        "| Bank | 18,540.98 |",
    ],
)
def test_figures_from_the_results_are_accepted(answer: str) -> None:
    assert unsupported_figures(answer, [RESULT]) == []


@pytest.mark.parametrize(
    ("answer", "missing"),
    [
        ("The balance is 18,540.89 USD.", ["18,540.89"]),
        ("Together that is 1,268,541.48.", ["1,268,541.48"]),
        ("About 18,500, or 18,540.", ["18,500", "18,540"]),
        ("**4500**", ["4500"]),
    ],
)
def test_other_figures_are_reported(answer: str, missing: list[str]) -> None:
    assert unsupported_figures(answer, [RESULT]) == missing
