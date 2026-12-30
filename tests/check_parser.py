"""Parser checks (no pytest). Run:

    .venv\\Scripts\\python.exe tests\\check_parser.py

Each case prints PASS or FAIL with the parsed result. Exit code 1 on any failure.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import evs  # noqa: E402
from evs import (  # noqa: E402
    STATUS_LABEL_MISSING,
    STATUS_OK,
    STATUS_VALUE_INVALID,
    STATUS_VALUE_MISSING,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
OK = STATUS_OK

# (fixture, expected status, expected value or None)
FIXTURE_CASES: list[tuple[str, str, Decimal | None]] = [
    ("credit_normal.html", OK, Decimal("12.40")),
    ("credit_zero.html", OK, Decimal("0.00")),
    ("credit_input_value.html", OK, Decimal("7.50")),
    ("credit_with_date.html", OK, Decimal("12.40")),
    ("credit_empty_value.html", STATUS_VALUE_MISSING, None),
    ("credit_junk_value.html", STATUS_VALUE_INVALID, None),
    ("credit_date_as_value.html", STATUS_VALUE_INVALID, None),
    ("credit_missing_label.html", STATUS_LABEL_MISSING, None),
    ("credit_layout_changed.html", STATUS_LABEL_MISSING, None),
]

# (description, raw text, expected status, expected value or None)
TEXT_CASES: list[tuple[str, str, str, Decimal | None]] = [
    ("same line, S$ prefix", "Last Recorded Credit: S$12.40", OK, Decimal("12.40")),
    ("next line, dollar prefix", "Last Recorded Credit\n$3.5", OK, Decimal("3.5")),
    ("equals sign, SGD prefix", "Last recorded credit = SGD 1,234.56", OK, Decimal("1234.56")),
    ("currency after colon + thousands", "Last Recorded Credit: S$1,234.56", OK, Decimal("1234.56")),
    ("zero with comma formatting", "Last Recorded Credit\nS$0.00", OK, Decimal("0.00")),
    ("trailing junk on number", "Last Recorded Credit: 12.4x", STATUS_VALUE_INVALID, None),
    ("bad thousands grouping", "Last Recorded Credit: 1,23", STATUS_VALUE_INVALID, None),
    ("implausibly large", "Last Recorded Credit: 1234567", STATUS_VALUE_INVALID, None),
    ("too many decimals", "Last Recorded Credit: 12.345", STATUS_VALUE_INVALID, None),
    ("label only", "Last Recorded Credit:", STATUS_VALUE_MISSING, None),
    ("label then unrelated row", "Last Recorded Credit\nMeter ID\n0012345678", STATUS_VALUE_MISSING, None),
    ("label absent", "Outstanding Balance: S$12.40", STATUS_LABEL_MISSING, None),
]

passed = 0
failed = 0


def report(name: str, ok: bool, detail: str) -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name:<44} {detail}")
    else:
        failed += 1
        print(f"FAIL  {name:<44} {detail}")


def describe(expected_status: str, expected_value: Decimal | None) -> str:
    if expected_value is not None:
        return f"S${expected_value:,.2f}"
    return expected_status


def main() -> int:
    print("Fixture checks (HTML -> text -> value)")
    for filename, expected_status, expected_value in FIXTURE_CASES:
        html = (FIXTURES / filename).read_text(encoding="utf-8")
        result = evs.parse_credit_html(html)
        ok = result.status == expected_status and result.value == expected_value
        actual = f"S${result.value:,.2f} (raw {result.raw!r})" if result.ok else result.status
        report(filename, ok, f"expected {describe(expected_status, expected_value):<14} got {actual}")

    # Real page captured by discover.py (balance may differ after a re-capture, so only check it parses).
    captured = FIXTURES / "captured_credit.html"
    if captured.exists():
        result = evs.parse_credit_html(captured.read_text(encoding="utf-8"))
        detail = f"got S${result.value:,.2f}" if result.ok else f"got {result.status}"
        report("captured_credit.html (real page)", result.ok, detail)

    print("\nText checks (inline edge cases)")
    for name, text, expected_status, expected_value in TEXT_CASES:
        result = evs.parse_credit_text(text)
        ok = result.status == expected_status and result.value == expected_value
        actual = f"S${result.value:,.2f}" if result.ok else result.status
        report(name, ok, f"expected {describe(expected_status, expected_value):<14} got {actual}")

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
