"""
Result tables for tiered billing.

Billing results must survive a round trip without losing information, so the
tables returned here use :class:`.Native` columns. Dates stay
:class:`datetime.date` instances, usage identifiers keep their original type
and every monetary value remains an exact :class:`decimal.Decimal`.
"""

from agate.billing.data_types import Native
from agate.table import Table

#: Columns of the per-record fee table.
FEE_COLUMNS = (
    'usage_id',
    'customer',
    'plan',
    'date',
    'quantity',
    'period',
    'position_start',
    'position_end',
    'tier_index',
    'tier_lower',
    'tier_upper',
    'tier_price',
    'tier_quantity',
    'amount',
    'fee',
    'tier_label',
    'details',
)

#: Columns of the monthly bill table.
BILL_COLUMNS = (
    'customer',
    'plan',
    'period',
    'record_count',
    'quantity',
    'total',
)


def fee_rows(allocations, price_table):
    """
    Flatten allocations into one row per record and tier.

    Each row keeps the record's original detail, its cumulative position and
    the part of its quantity and fee that belongs to one tier.
    """
    rows = []

    for key, group in allocations.items():
        plan_name, period = key[1], key[2]
        plan = price_table.require(plan_name)

        for item in group:
            record = item['record']
            pieces = item['pieces'] or ({
                'tier_index': None,
                'tier_lower': None,
                'tier_upper': None,
                'price': None,
                'quantity': None,
                'amount': item['fee'],
            },)

            for piece in pieces:
                tier = plan.tiers[piece['tier_index']] if piece['tier_index'] is not None else None

                rows.append({
                    'usage_id': record.usage_id,
                    'customer': record.customer,
                    'plan': record.plan,
                    'date': record.date,
                    'quantity': record.quantity,
                    'period': period,
                    'position_start': item['start'],
                    'position_end': item['end'],
                    'tier_index': piece['tier_index'],
                    'tier_lower': piece['tier_lower'],
                    'tier_upper': piece['tier_upper'],
                    'tier_price': piece['price'],
                    'tier_quantity': piece['quantity'],
                    'amount': piece['amount'],
                    'fee': item['fee'],
                    'tier_label': tier.label if tier is not None else None,
                    'details': record.details,
                })

    return rows


def fee_table(allocations, price_table):
    """
    Build the per-record fee :class:`.Table`.
    """
    return _table(fee_rows(allocations, price_table), FEE_COLUMNS)


def bill_rows(bills):
    """
    Flatten monthly bills into one row per customer, plan and month.
    """
    rows = []

    for key, bill in bills.items():
        rows.append({
            'customer': bill['customer'],
            'plan': bill['plan'],
            'period': bill['period'],
            'record_count': bill['record_count'],
            'quantity': bill['quantity'],
            'total': bill['total'],
            'tiers': bill['tiers'],
        })

    return rows


def bill_table(bills):
    """
    Build the monthly bill :class:`.Table`.
    """
    return _table(bill_rows(bills), BILL_COLUMNS)


def _table(rows, columns):
    return Table(
        [[row[column] for column in columns] for row in rows],
        list(columns),
        [Native() for _ in columns],
    )
