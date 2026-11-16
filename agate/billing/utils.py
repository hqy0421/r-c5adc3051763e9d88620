"""
Small helpers shared by agate's billing support.

All arithmetic in this package is done in a decimal context that is large
enough to avoid silently rounding exact :class:`decimal.Decimal` values.
"""

import re
from contextlib import contextmanager
from datetime import date, datetime
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, Decimal, InvalidOperation, localcontext

from agate.exceptions import BillingError

#: Matches the runs of digits used to sort identifiers naturally.
_DIGITS = re.compile(r'(\d+)')


@contextmanager
def exact_context():
    """
    A decimal context which does not round ordinary billing values.

    Python's default context has 28 significant digits. That is enough for
    most amounts, but it is possible to lose precision when multiplying long
    quantities by long prices. Billing results must be exact, so this context
    disables effectively all rounding.
    """
    with localcontext() as ctx:
        ctx.prec = MAX_PREC
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        yield ctx


def to_decimal(value, label='value'):
    """
    Cast a value to an exact :class:`decimal.Decimal`.

    Unlike :class:`.Number`, this helper rejects booleans, nulls and
    non-finite values, because none of those make sense for a quantity or a
    unit price.
    """
    if isinstance(value, bool):
        raise BillingError('%s must be a number, not a boolean.' % label)

    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(repr(value))
    elif isinstance(value, str):
        text = value.strip()

        if not text:
            raise BillingError('%s must be a number, not an empty string.' % label)

        try:
            result = Decimal(text)
        except (InvalidOperation, ValueError):
            raise BillingError('Can not parse %s "%s" as a number.' % (label, value))
    else:
        try:
            result = Decimal(value)
        except (InvalidOperation, TypeError, ValueError):
            raise BillingError('Can not parse %s "%s" as a number.' % (label, value))

    if not result.is_finite():
        raise BillingError('%s must be a finite number.' % label)

    return result


def to_date(value):
    """
    Cast a value to a :class:`datetime.date`.

    Dates are kept as native :class:`datetime.date` objects, never as
    strings, so that result tables retain agate's :class:`.Date` type.
    """
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if isinstance(value, str):
        text = value.strip()

        try:
            return date.fromisoformat(text)
        except ValueError:
            try:
                return datetime.fromisoformat(text).date()
            except ValueError:
                pass

    raise BillingError('Can not parse date "%s".' % (value,))


def month_label(value):
    """
    Return the business month of a date as ``YYYY-MM``.
    """
    return '%04d-%02d' % (value.year, value.month)


def to_month(value):
    """
    Normalize a business month to its ``YYYY-MM`` label.
    """
    if isinstance(value, (datetime, date)):
        return month_label(to_date(value))

    if isinstance(value, (tuple, list)):
        if len(value) != 2:
            raise BillingError('A business month must be a date or a "YYYY-MM" string.')

        year, month = value

        try:
            year = int(year)
            month = int(month)
        except (TypeError, ValueError):
            raise BillingError('A business month must be a date or a "YYYY-MM" string.')

        if not 1 <= month <= 12:
            raise BillingError('Month must be between 1 and 12.')

        return '%04d-%02d' % (year, month)

    if isinstance(value, str):
        text = value.strip()

        if len(text) == 7:
            try:
                date.fromisoformat(text + '-01')
            except ValueError:
                pass
            else:
                return text

        if len(text) == 10:
            try:
                return month_label(date.fromisoformat(text))
            except ValueError:
                pass

    raise BillingError('Can not parse business month "%s".' % (value,))


def id_sort_key(value):
    """
    A deterministic, natural sort key for usage identifiers.

    Numeric identifiers sort numerically and identifiers containing digit
    runs (for example ``U2`` and ``U10``) sort naturally.
    """
    if isinstance(value, bool):
        return (2, str(value))

    if isinstance(value, int):
        return (0, Decimal(value))

    if isinstance(value, Decimal):
        return (0, value)

    if isinstance(value, float):
        return (0, to_decimal(value, 'usage id'))

    parts = []

    for part in _DIGITS.split(str(value)):
        if not part:
            continue

        if part.isdigit():
            parts.append((0, int(part)))
        else:
            parts.append((1, part))

    return (1, tuple(parts))


def value_sort_key(value):
    """
    A deterministic sort key for customer and plan identifiers.
    """
    if value is None:
        return (0, '')

    if isinstance(value, bool):
        return (1, str(value))

    if isinstance(value, (int, Decimal, float)):
        return (1, to_decimal(value, 'identifier'))

    return (2, str(value))


def format_decimal(value):
    """
    Format a Decimal without an exponent or trailing zeroes.
    """
    if value == 0:
        return '0'

    text = format(value, 'f')

    if '.' in text:
        text = text.rstrip('0').rstrip('.')

    return text
