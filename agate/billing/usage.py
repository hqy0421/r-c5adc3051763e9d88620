"""
Usage records: the mutable input side of tiered billing.

:class:`UsageRecord` is immutable. Changes are described by
:class:`UsageChange` operations, which the ledger validates and applies as a
single batch.
"""

from agate.billing.utils import to_date, to_decimal
from agate.exceptions import BillingError

#: The default sorting rule inside a business month: date, then usage id.
DEFAULT_ORDER = ('date', 'usage_id')


class UsageRecord:
    """
    One metered usage entry.

    :param usage_id:
        A unique identifier for this usage entry. It is used to break ties
        between records on the same date when cumulative positions are
        assigned, so it must be comparable and unique.
    :param customer:
        The customer the usage belongs to.
    :param plan:
        The name of a plan in the price table.
    :param date:
        A :class:`datetime.date`, :class:`datetime.datetime` or an ISO
        ``YYYY-MM-DD`` string. The business month is taken from this date.
    :param quantity:
        The amount of usage. Must be an exact, non-negative number.
    :param details:
        Optional immutable metadata. Provided as a mapping it is stored as a
        sorted tuple of pairs so that the record can be shared and hashed.
    """
    __slots__ = ['_usage_id', '_customer', '_plan', '_date', '_quantity', '_details']

    def __init__(self, usage_id, customer, plan, date, quantity, details=None):
        if usage_id is None:
            raise BillingError('A usage record must have an id.')

        if customer is None:
            raise BillingError('A usage record must have a customer.')

        if plan is None:
            raise BillingError('A usage record must have a plan.')

        quantity = to_decimal(quantity, 'usage quantity')

        if quantity < 0:
            raise BillingError('Usage quantities must not be negative.')

        if details is not None and not isinstance(details, tuple):
            if hasattr(details, 'items'):
                details = tuple(sorted(details.items(), key=lambda item: str(item[0])))
            else:
                details = tuple(details)

        self._usage_id = usage_id
        self._customer = customer
        self._plan = plan
        self._date = to_date(date)
        self._quantity = quantity
        self._details = details

    @property
    def usage_id(self):
        """
        The unique identifier of this usage entry.
        """
        return self._usage_id

    @property
    def customer(self):
        """
        The customer this usage belongs to.
        """
        return self._customer

    @property
    def plan(self):
        """
        The plan name this usage is priced against.
        """
        return self._plan

    @property
    def date(self):
        """
        The native usage date.
        """
        return self._date

    @property
    def quantity(self):
        """
        The exact usage quantity as a :class:`decimal.Decimal`.
        """
        return self._quantity

    @property
    def details(self):
        """
        The original metadata, or :code:`None`.
        """
        return self._details

    def replace(self, **values):
        """
        Return a copy of this record with some values replaced.
        """
        usage_id = values.pop('usage_id', self._usage_id)
        customer = values.pop('customer', self._customer)
        plan = values.pop('plan', self._plan)
        date = values.pop('date', self._date)
        quantity = values.pop('quantity', self._quantity)
        details = values.pop('details', self._details)

        if values:
            raise TypeError('Unknown usage fields: %s' % ', '.join(sorted(values)))

        return UsageRecord(usage_id, customer, plan, date, quantity, details)

    def to_dict(self):
        """
        Return this record as a dictionary.
        """
        return {
            'usage_id': self._usage_id,
            'customer': self._customer,
            'plan': self._plan,
            'date': self._date,
            'quantity': self._quantity,
            'details': self._details,
        }

    def __eq__(self, other):
        if not isinstance(other, UsageRecord):
            return NotImplemented

        return self.to_dict() == other.to_dict()

    def __hash__(self):
        return hash((self._usage_id, self._customer, self._plan, self._date, self._quantity))

    def __repr__(self):
        return 'UsageRecord(%r, %r, %r, %r, %r)' % (
            self._usage_id,
            self._customer,
            self._plan,
            self._date,
            self._quantity,
        )


class UsageChange:
    """
    A change to the usage ledger.

    Changes are only applied by :meth:`.BillingLedger.apply` (or its aliases
    :meth:`~.BillingLedger.add_usage`, :meth:`~.BillingLedger.update_usage`
    and :meth:`~.BillingLedger.delete_usage`). A sequence of changes is
    validated and applied atomically: either every change takes effect or
    none of them do. When several changes touch the same record, the final
    state of that record is what counts.

    :param kind:
        One of ``"add"``, ``"update"`` or ``"delete"``.
    :param usage:
        The :class:`UsageRecord` to add, or, for an update, the record's new
        values. A dictionary is also accepted.
    :param usage_id:
        The identifier of the record to update or delete.
    """
    __slots__ = ['_kind', '_usage', '_usage_id']

    def __init__(self, kind, usage=None, usage_id=None):
        if kind not in ('add', 'update', 'delete'):
            raise BillingError('Unknown usage change "%s".' % (kind,))

        if kind == 'add':
            if isinstance(usage, dict):
                usage = _record_from_dict(usage)
            elif not isinstance(usage, UsageRecord):
                raise BillingError('An add change requires a UsageRecord.')

            usage_id = usage.usage_id
        elif kind == 'update':
            if usage_id is None and isinstance(usage, UsageRecord):
                usage_id = usage.usage_id

            if usage_id is None and isinstance(usage, dict):
                usage_id = usage.get('usage_id')

            if usage_id is None:
                raise BillingError('An update change requires a usage id.')

            if isinstance(usage, dict):
                if 'usage_id' not in usage:
                    usage = dict(usage, usage_id=usage_id)
                usage = _record_from_dict(usage)
            elif isinstance(usage, UsageRecord):
                pass
            else:
                raise BillingError('An update change requires a UsageRecord or a mapping.')
        elif kind == 'delete':
            if usage_id is None and isinstance(usage, UsageRecord):
                usage_id = usage.usage_id

            if usage_id is None:
                raise BillingError('A delete change requires a usage id.')

            usage = None

        self._kind = kind
        self._usage = usage
        self._usage_id = usage_id

    @classmethod
    def add(cls, usage):
        """
        Create an ``add`` change.
        """
        return cls('add', usage)

    @classmethod
    def update(cls, usage, usage_id=None):
        """
        Create an ``update`` change.

        :param usage:
            The record's new values, as a :class:`UsageRecord` or a mapping.
        :param usage_id:
            The identifier of the record being updated. This differs from
            ``usage.usage_id`` only when the record is being renamed.
        """
        return cls('update', usage, usage_id=usage_id)

    @classmethod
    def delete(cls, usage_id):
        """
        Create a ``delete`` change.
        """
        return cls('delete', usage_id=usage_id)

    @property
    def kind(self):
        """
        The change kind: ``"add"``, ``"update"`` or ``"delete"``.
        """
        return self._kind

    @property
    def usage_id(self):
        """
        The identifier of the affected usage record.
        """
        return self._usage_id

    @property
    def usage(self):
        """
        The new :class:`UsageRecord`, or :code:`None` for deletes.
        """
        return self._usage

    def __repr__(self):
        return 'UsageChange(%r, %r)' % (self._kind, self._usage_id)


def _record_from_dict(values):
    missing = [k for k in ('usage_id', 'customer', 'plan', 'date', 'quantity') if k not in values]

    if missing:
        raise BillingError('Usage is missing required fields: %s' % ', '.join(missing))

    unknown = set(values) - {'usage_id', 'customer', 'plan', 'date', 'quantity', 'details'}

    if unknown:
        raise BillingError('Unknown usage fields: %s' % ', '.join(sorted(unknown)))

    return UsageRecord(
        values['usage_id'],
        values['customer'],
        values['plan'],
        values['date'],
        values['quantity'],
        values.get('details'),
    )
