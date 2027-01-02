"""CSV files people open in a spreadsheet: a cell that a spreadsheet would run as a formula (a company
named "=HYPERLINK(...)", a table's label "@SUM") is written as text, with an apostrophe before it.
Numbers, negative ones too, stay numbers."""

from __future__ import annotations

import csv
import re
from typing import Any

# What starts a formula: these, also after spaces or control characters, and their full-width forms.
_FORMULA = re.compile(r"^[\s\x00-\x1f\ufeff\u200b]*[=+\-@\uff1d\uff0b\uff0d\uff20]|^[\t\r\n]")
# "-12.5", "+3%", "-1,234.50", "-" and "--" (nothing in a printed table): no formula.
_NUMBER = re.compile(r"^\s*[+-]?\s*[\d.,\u00a0 ]*\d[\d.,\u00a0 ]*%?\s*$|^\s*-+\s*$")


def cell(value: Any) -> Any:
    if not isinstance(value, str) or not _FORMULA.search(value) or _NUMBER.match(value):
        return value
    return "'" + value


class Writer:
    """csv.writer whose every cell is safe."""

    def __init__(self, out) -> None:
        self._w = csv.writer(out)

    def writerow(self, row) -> None:
        self._w.writerow([cell(v) for v in row])


class DictWriter(csv.DictWriter):
    def _dict_to_list(self, rowdict):
        return [cell(v) for v in super()._dict_to_list(rowdict)]
