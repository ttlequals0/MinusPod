"""History CSV export neutralises cells a spreadsheet would run as formulas."""
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('history_csv_safety_test_')

from api.history import _csv_safe_row  # noqa: E402


@pytest.mark.parametrize('lead', ['=', '+', '-', '@', '\t', '\r'])
def test_a_formula_lead_is_quoted(lead):
    assert _csv_safe_row({'a': f'{lead}SUM(1)'}) == {'a': f"'{lead}SUM(1)"}


def test_other_cells_are_unchanged():
    row = {'a': 'Plain title', 'b': 12, 'c': -3.5, 'd': None, 'e': 'x=1', 'f': ''}
    assert _csv_safe_row(row) == row
