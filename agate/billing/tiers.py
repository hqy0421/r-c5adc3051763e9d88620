"""
The price side of tiered billing: :class:`Tier`, :class:`Plan` and
:class:`PriceTable`.

A tier table describes a progressive ("graduated") price. Each tier covers
a range of a customer's cumulative usage in one business month. Only the part
of a usage record that falls inside a tier is charged at that tier's unit
price.

Tiers are contiguous and start at zero. The ``upper`` of a tier is the
cumulative quantity at which it ends::

    tiers = [
        (100, Decimal('0.10')),          # first 100 units at 0.10
        (500, Decimal('0.08')),          # next 400 units at 0.08
        (None, Decimal('0.05')),         # everything above 500 at 0.05
    ]

A finite final upper bound is allowed. Usage above it continues at the final
tier's unit price, so the two forms below are equivalent::

    [Tier(500, Decimal('0.08')), Tier(None, Decimal('0.05'))]
    [Tier(500, Decimal('0.05'))]

The second form is convenient for "all usage above 500 costs 0.05", but the
first form produces more informative tier detail.
"""

from agate.billing.utils import to_decimal
from agate.exceptions import TierValidationError

ZERO = to_decimal(0)

#: Columns of the tier table.
_PLAN_COLUMNS = ('plan', 'tier_index', 'lower', 'upper', 'price', 'label')


class Tier:
    """
    One step of a progressive price table.

    :param upper:
        The cumulative quantity at which this tier ends, or :code:`None` for
        an unbounded final tier. Must be greater than zero and greater than
        the previous tier's upper bound.
    :param price:
        The exact unit price charged for usage inside this tier.
    :param label:
        An optional human-readable label, retained on computed results.
    """
    __slots__ = ['_upper', '_price', '_label']

    def __init__(self, upper, price, label=None):
        if upper is not None:
            upper = to_decimal(upper, 'tier upper bound')

            if upper <= 0:
                raise TierValidationError('Tier upper bounds must be greater than zero.')

        price = to_decimal(price, 'tier price')

        if price < 0:
            raise TierValidationError('Tier prices must not be negative.')

        self._upper = upper
        self._price = price
        self._label = label

    @property
    def upper(self):
        """
        The inclusive cumulative bound of this tier, or :code:`None`.
        """
        return self._upper

    @property
    def price(self):
        """
        This tier's exact unit price as a :class:`decimal.Decimal`.
        """
        return self._price

    @property
    def label(self):
        """
        This tier's optional label.
        """
        return self._label

    def __eq__(self, other):
        if not isinstance(other, Tier):
            return NotImplemented

        return (self._upper, self._price, self._label) == (other._upper, other._price, other._label)

    def __hash__(self):
        return hash((self._upper, self._price, self._label))

    def __repr__(self):
        return 'Tier(%r, %r%s)' % (
            self._upper,
            self._price,
            ', label=%r' % self._label if self._label is not None else '',
        )


class Plan:
    """
    A named price table made of contiguous :class:`.Tier` instances.

    :param name:
        The plan's identifier. Usage records refer to this value.
    :param tiers:
        A sequence of :class:`.Tier` instances, ``(upper, price)`` tuples,
        ``(lower, upper, price)`` tuples or mappings with ``upper`` and
        ``price`` keys. The tiers must be contiguous, ascending and start at
        zero.
    :param revision:
        An optional revision number. The ledger increments it when a plan's
        tiers change.
    """
    __slots__ = ['_name', '_tiers', '_revision']

    def __init__(self, name, tiers, revision=1):
        if name is None or (isinstance(name, str) and not name.strip()):
            raise TierValidationError('A plan must have a non-empty name.')

        self._name = name
        self._tiers = _normalize_tiers(tiers)
        self._revision = int(revision)

    @property
    def name(self):
        """
        The plan's identifier.
        """
        return self._name

    @property
    def tiers(self):
        """
        A tuple of :class:`.Tier` instances.
        """
        return self._tiers

    @property
    def revision(self):
        """
        The plan's revision number.
        """
        return self._revision

    def lower_bound(self, index):
        """
        The cumulative quantity at which the tier at ``index`` starts.
        """
        if index == 0:
            return ZERO

        return self.tiers[index - 1].upper

    def price_at(self, cumulative):
        """
        The unit price that applies to the next unit after ``cumulative``.

        This is most useful for explaining a single record. Use
        :meth:`.BillingLedger.fee_for` for actual progressive charging.
        """
        cumulative = to_decimal(cumulative, 'cumulative quantity')

        for tier in self.tiers:
            if tier.upper is None or cumulative < tier.upper:
                return tier.price

        return self.tiers[-1].price

    def copy_with(self, tiers=None, revision=None):
        """
        Return a new plan with different tiers or revision.
        """
        return Plan(
            self._name,
            self._tiers if tiers is None else tiers,
            self._revision if revision is None else revision,
        )

    def to_rows(self):
        """
        Return this plan's tiers as dictionaries, for reporting.
        """
        rows = []

        for index, tier in enumerate(self._tiers):
            rows.append({
                'plan': self._name,
                'tier_index': index,
                'lower': self.lower_bound(index),
                'upper': tier.upper,
                'price': tier.price,
                'label': tier.label,
            })

        return tuple(rows)

    def __eq__(self, other):
        if not isinstance(other, Plan):
            return NotImplemented

        return (self._name, self._tiers) == (other._name, other._tiers)

    def __hash__(self):
        return hash((self._name, self._tiers))

    def __repr__(self):
        return 'Plan(%r, %r, revision=%r)' % (self._name, list(self._tiers), self._revision)


class PriceTable:
    """
    A collection of named :class:`.Plan` instances.

    :param plans:
        A mapping of plan name to a :class:`.Plan`, a sequence of tiers, or a
        sequence of :class:`.Plan` instances.
    """
    __slots__ = ['_plans']

    def __init__(self, plans=None):
        self._plans = {}

        if plans is None:
            return

        if isinstance(plans, PriceTable):
            self._plans = dict(plans._plans)
            return

        if isinstance(plans, Plan):
            plans = [plans]

        if hasattr(plans, 'items'):
            items = plans.items()
        else:
            items = ((plan.name, plan) for plan in plans)

        for name, plan in items:
            self.add(name, plan)

    def add(self, name, plan):
        """
        Add or replace a plan in this table.

        :param name:
            The plan name. If ``plan`` is a :class:`.Plan`, its name must
            match.
        :param plan:
            A :class:`.Plan`, a sequence of tiers, or a mapping with a
            ``tiers`` key.
        """
        if isinstance(plan, Plan):
            if plan.name != name:
                raise TierValidationError(
                    'Plan name "%s" does not match the price table key "%s".' % (plan.name, name)
                )
        elif isinstance(plan, dict) and 'tiers' in plan:
            plan = Plan(name, plan['tiers'], revision=plan.get('revision', 1))
        else:
            plan = Plan(name, plan)

        self._plans[name] = plan

        return self

    @property
    def plans(self):
        """
        A mapping of plan name to :class:`.Plan`.
        """
        return dict(self._plans)

    @property
    def plan_names(self):
        """
        The plan names, in insertion order.
        """
        return tuple(self._plans.keys())

    def get(self, name, default=None):
        """
        Retrieve a plan by name.
        """
        return self._plans.get(name, default)

    def require(self, name):
        """
        Retrieve a plan by name or raise :class:`.MissingPlanError`.
        """
        from agate.exceptions import MissingPlanError

        try:
            return self._plans[name]
        except KeyError:
            raise MissingPlanError('No plan named "%s" exists in the price table.' % (name,))

    def without(self, name):
        """
        Return a new price table without the named plan.
        """
        result = PriceTable()
        result._plans = {n: p for n, p in self._plans.items() if n != name}

        return result

    def with_plan(self, plan):
        """
        Return a new price table with the given plan added or replaced.
        """
        result = PriceTable()
        result._plans = dict(self._plans)
        result.add(plan.name, plan)

        return result

    def to_table(self):
        """
        Return the price table as an :class:`.Table` with one row per tier.
        """
        return _plan_table(tuple(self._plans.values()))

    def __contains__(self, name):
        return name in self._plans

    def __getitem__(self, name):
        return self.require(name)

    def __iter__(self):
        return iter(self._plans)

    def __len__(self):
        return len(self._plans)

    def __eq__(self, other):
        if not isinstance(other, PriceTable):
            return NotImplemented

        return self._plans == other._plans

    def __repr__(self):
        return 'PriceTable(%r)' % (list(self._plans.values()),)


class PriceChange:
    """
    A change to the price table that can be batched with usage changes.

    Use :class:`.BillingLedger.apply` to apply usage changes and price
    changes in one atomic batch. Both sources are resolved against the final
    state of the batch: for example, a usage record may be moved onto a plan
    introduced by the same batch.

    :param kind:
        Either ``"set_plan"`` or ``"remove_plan"``.
    :param name:
        The plan name.
    :param tiers:
        For ``"set_plan"``, the new tier sequence.
    :param revision:
        An optional plan revision. Defaults to the previous revision plus
        one.
    """
    __slots__ = ['_kind', '_name', '_tiers', '_revision']

    def __init__(self, kind, name, tiers=None, revision=None):
        if kind not in ('set_plan', 'remove_plan'):
            raise TierValidationError('Unknown price change "%s".' % (kind,))

        if kind == 'set_plan' and tiers is None:
            raise TierValidationError('Setting a plan requires tiers.')

        self._kind = kind
        self._name = name
        self._tiers = tiers
        self._revision = revision

    @classmethod
    def set_plan(cls, name, tiers, revision=None):
        """
        Create a ``set_plan`` change.
        """
        return cls('set_plan', name, tiers, revision)

    @classmethod
    def remove_plan(cls, name):
        """
        Create a ``remove_plan`` change.
        """
        return cls('remove_plan', name)

    @property
    def kind(self):
        """
        ``"set_plan"`` or ``"remove_plan"``.
        """
        return self._kind

    @property
    def name(self):
        """
        The affected plan name.
        """
        return self._name

    @property
    def tiers(self):
        """
        The new tiers for a ``set_plan`` change.
        """
        return self._tiers

    @property
    def revision(self):
        """
        The explicit plan revision, or :code:`None`.
        """
        return self._revision

    def __repr__(self):
        return 'PriceChange(%r, %r)' % (self._kind, self._name)


def _normalize_tiers(tiers):
    if tiers is None:
        raise TierValidationError('A plan must have at least one tier.')

    tiers = tuple(tiers)

    if not tiers:
        raise TierValidationError('A plan must have at least one tier.')

    normalized = []
    previous_upper = None

    for index, tier in enumerate(tiers):
        if isinstance(tier, Tier):
            normalized.append(tier)
            upper = tier.upper
        elif isinstance(tier, dict):
            if 'price' not in tier:
                raise TierValidationError('Tier %i is missing a price.' % index)

            upper = tier.get('upper', tier.get('threshold'))
            normalized.append(Tier(upper, tier['price'], tier.get('label')))
        elif isinstance(tier, (tuple, list)):
            if len(tier) == 2:
                upper, price = tier
            elif len(tier) == 3:
                lower, upper, price = tier

                if index == 0:
                    if to_decimal(lower) != 0:
                        raise TierValidationError('The first tier must start at zero.')
                elif previous_upper is None or to_decimal(lower) != previous_upper:
                    raise TierValidationError(
                        'Tier %i starts at %s, but the previous tier ends at %s.'
                        % (index, lower, previous_upper)
                    )
            else:
                raise TierValidationError('Unrecognized tier at index %i.' % index)

            normalized.append(Tier(upper, price))
        else:
            raise TierValidationError('Unrecognized tier at index %i.' % index)

        if index < len(tiers) - 1:
            if upper is None:
                raise TierValidationError('Only the final tier may be unbounded.')

            upper = to_decimal(upper, 'tier upper bound')

            if previous_upper is not None and upper <= previous_upper:
                raise TierValidationError('Tier upper bounds must be strictly increasing.')

            previous_upper = upper
        elif upper is not None:
            upper = to_decimal(upper, 'tier upper bound')

            if previous_upper is not None and upper <= previous_upper:
                raise TierValidationError('Tier upper bounds must be strictly increasing.')

    return tuple(normalized)


def _plan_table(plans):
    from agate.billing.data_types import Native
    from agate.table import Table

    rows = []

    for plan in plans:
        for row in plan.to_rows():
            rows.append([row[column] for column in _PLAN_COLUMNS])

    return Table(
        rows,
        list(_PLAN_COLUMNS),
        [Native() for _ in _PLAN_COLUMNS],
    )
