"""
The pure computation behind tiered billing.

Nothing in this module mutates state. Given a price table and a set of usage
records it computes:

* the deterministic order of records inside each billing group,
* the cumulative position of every record before and after it is charged,
* the split of every record across the price tiers it touches,
* the exact fee of every record, and
* monthly bill totals.

Records are grouped by customer, plan and business month. Inside a group,
records are ordered by date and then by usage id, so replaying an
out-of-order usage entry moves every later record across the tier boundaries
with it.
"""

from agate.billing.utils import exact_context, id_sort_key, month_label, to_decimal, value_sort_key
from agate.exceptions import BillingError

#: A usage record contributes no fee and no detail row.
EMPTY = ()


def group_key(record):
    """
    The billing group of a record: customer, plan and business month.
    """
    return (record.customer, record.plan, month_label(record.date))


def sort_key(record, ordering=None):
    """
    The position of a record inside its billing group.

    By default records are ordered by date and then by usage id. An explicit
    ``ordering`` is a sequence of field names, which may include ``"date"``,
    ``"usage_id"`` and any other attribute of :class:`.UsageRecord`.
    """
    fields = ordering or ('date', 'usage_id')
    key = []

    for field in fields:
        if field == 'date':
            key.append((0, record.date))
        elif field == 'usage_id':
            key.append((0,) + id_sort_key(record.usage_id))
        elif field == 'quantity':
            key.append((0, record.quantity))
        elif field == 'customer':
            key.append((0,) + value_sort_key(record.customer))
        elif field == 'plan':
            key.append((0,) + value_sort_key(record.plan))
        else:
            raise BillingError('Can not order usage by "%s".' % (field,))

    return tuple(key)


def order_records(records, ordering=None):
    """
    Return records in billing order.
    """
    return sorted(records, key=lambda record: sort_key(record, ordering))


def allocate(records, plan, ordering=None):
    """
    Allocate cumulative usage to tiers for one billing group.

    :param records:
        The usage records of a single group. They are ordered internally.
    :param plan:
        The :class:`.Plan` whose tiers price the group.
    :param ordering:
        An optional ordering, as accepted by :func:`sort_key`.
    :returns:
        A tuple of dictionaries with the allocation of each record.
    """
    ordered = order_records(records, ordering)
    tiers = plan.tiers
    bounds = [tier.upper for tier in tiers]
    prices = [tier.price for tier in tiers]
    last = len(tiers) - 1

    allocations = []
    cumulative = to_decimal(0)

    with exact_context():
        for record in ordered:
            start = cumulative
            quantity = record.quantity
            cumulative = start + quantity
            remaining = quantity
            pieces = []

            for index in range(last + 1):
                if remaining <= 0:
                    break

                upper = bounds[index]

                # The final tier absorbs everything that is left, whether or
                # not it declares an upper bound.
                if index < last and start >= upper:
                    continue

                lower_bound = bounds[index - 1] if index > 0 else to_decimal(0)
                lower_position = max(start, lower_bound)
                available = remaining

                if index < last:
                    available = min(available, upper - lower_position)

                if available <= 0:
                    continue

                pieces.append({
                    'tier_index': index,
                    'tier_lower': lower_bound,
                    'tier_upper': upper,
                    'quantity': available,
                    'price': prices[index],
                    'amount': available * prices[index],
                })

                remaining -= available

            fee = sum((piece['amount'] for piece in pieces), to_decimal(0))

            allocations.append({
                'record': record,
                'start': start,
                'end': cumulative,
                'quantity': quantity,
                'pieces': tuple(pieces),
                'fee': fee,
            })

    return tuple(allocations)


def allocate_many(groups, price_table, ordering=None):
    """
    Allocate every group of records.

    :param groups:
        A mapping of group key to a sequence of usage records.
    :param price_table:
        A :class:`.PriceTable`.
    :param ordering:
        An optional ordering, as accepted by :func:`sort_key`.
    :returns:
        A dictionary mapping group key to the tuple of allocations returned
        by :func:`allocate`.
    """
    result = {}

    for key, records in groups.items():
        plan = price_table.require(key[1])
        result[key] = allocate(records, plan, ordering)

    return result


def aggregate_bills(allocations, price_table):
    """
    Roll allocations up into one bill per customer, plan and business month.

    :param allocations:
        A mapping of group key to allocations, as returned by
        :func:`allocate_many`.
    :param price_table:
        A :class:`.PriceTable`.
    :returns:
        A dictionary mapping group key to bill totals.
    """
    bills = {}

    with exact_context():
        for key, group in allocations.items():
            customer, plan_name, period = key
            plan = price_table.require(plan_name)
            quantity = sum((item['quantity'] for item in group), to_decimal(0))
            total = sum((item['fee'] for item in group), to_decimal(0))
            tier_lines = {}

            for item in group:
                for piece in item['pieces']:
                    line = tier_lines.setdefault(piece['tier_index'], {
                        'quantity': to_decimal(0),
                        'amount': to_decimal(0),
                    })
                    line['quantity'] += piece['quantity']
                    line['amount'] += piece['amount']

            tiers = []

            for index in sorted(tier_lines):
                tiers.append({
                    'tier_index': index,
                    'tier_lower': plan.lower_bound(index),
                    'tier_upper': plan.tiers[index].upper,
                    'price': plan.tiers[index].price,
                    'quantity': tier_lines[index]['quantity'],
                    'amount': tier_lines[index]['amount'],
                })

            bills[key] = {
                'customer': customer,
                'plan': plan_name,
                'period': period,
                'record_count': len(group),
                'quantity': quantity,
                'total': total,
                'tiers': tuple(tiers),
            }

    return bills


def summarize(allocations):
    """
    Return simple per-group totals without a price table.
    """
    summary = {}

    with exact_context():
        for key, group in allocations.items():
            summary[key] = {
                'record_count': len(group),
                'quantity': sum((item['quantity'] for item in group), to_decimal(0)),
                'total': sum((item['fee'] for item in group), to_decimal(0)),
            }

    return summary
