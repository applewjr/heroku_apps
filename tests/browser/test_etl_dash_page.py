"""/etl_dash in a real Chrome: a click on a column's header sorts its table.
The server's own side is tests/test_etl_dash.py, whose fake database this uses.
"""

from decimal import Decimal

import test_etl_dash as dash
from support import _admin_headers


def test_a_header_sorts_its_table_and_again_turns_it_round(visit, monkeypatch):
    dash.dash_db.__wrapped__(monkeypatch)({'vw_prod_traffic_today': (['page', 'people', 'vs_usual_pct', 'day'], [
        ('smush', 90, Decimal('-3.5'), '12-28'), ('Chainle', 1200, Decimal('12.0'), '12-09'),
        ('blossom', 7, None, '12-10')])})
    v = visit(phone=False)
    v.context.set_extra_http_headers({'Authorization': _admin_headers(monkeypatch)['Authorization']})
    v.open('/etl_dash/1')
    table = v.page.locator('.table-wrap').first

    def click(column):
        table.locator('th button', has_text=column).click()
        return [row.split('\t')[0] for row in table.locator('tbody tr').all_inner_texts()]

    # Numbers as numbers, biggest first, and a blank last both ways round.
    assert click('people') == ['Chainle', 'smush', 'blossom']
    assert click('people') == ['blossom', 'smush', 'Chainle']
    assert click('vs_usual_pct') == ['Chainle', 'smush', 'blossom']
    assert click('vs_usual_pct') == ['smush', 'Chainle', 'blossom']
    assert click('page') == ['blossom', 'Chainle', 'smush']
    assert click('day') == ['Chainle', 'blossom', 'smush']
    assert table.locator('th[aria-sort]').all_inner_texts() == ['day']
    v.assert_clean(fits=True)
