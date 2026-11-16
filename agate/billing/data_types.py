"""
Data types used by billing result tables.

Billing results are deliberately lossless: identifiers and quantities keep
their native Python types and monetary values stay :class:`decimal.Decimal`
instances. The :class:`.Native` type therefore casts nothing.
"""

from datetime import date, datetime
from decimal import Decimal

from agate.billing.utils import format_decimal
from agate.data_types.base import DataType


class Native(DataType):
    """
    A data type which leaves values exactly as they were given.

    Dates stay :class:`datetime.date` objects, integers stay integers,
    :class:`decimal.Decimal` values keep all of their digits and strings are
    not stripped or nulled.

    Unlike :class:`.Number`, no value is converted to a ``float`` when
    serialized to JSON. Decimals are serialized as decimal strings so that
    precision survives the round trip.
    """
    def cast(self, d):
        return d

    def csvify(self, d):
        if d is None:
            return None

        if isinstance(d, Decimal):
            return format_decimal(d)

        if isinstance(d, (date, datetime)):
            return d.isoformat()

        if isinstance(d, (tuple, list)):
            return ';'.join(
                '%s=%s' % (item[0], item[1])
                if isinstance(item, (tuple, list)) and len(item) == 2
                else format_decimal(item) if isinstance(item, Decimal) else str(item)
                for item in d
            )

        return d

    def jsonify(self, d):
        if d is None:
            return None

        if isinstance(d, Decimal):
            return format_decimal(d)

        if isinstance(d, (date, datetime)):
            return d.isoformat()

        if isinstance(d, (tuple, list)):
            return list(d)

        return d
