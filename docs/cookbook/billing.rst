========
Billing
========

agate includes a small billing engine for graduated ("progressive") prices:
the first units a customer uses in a month cost one price, the next units
another, and so on. It is built around *usage records*, not monthly totals,
so a back-dated entry can be repriced exactly.

Define the price table
======================

A :class:`.Plan` is a contiguous list of tiers. Each tier's ``upper`` is the
cumulative quantity at which it ends; ``None`` means "everything above".

.. code-block:: python

    price_table = agate.PriceTable({
        'gold': [
            (100, Decimal('0.10')),     # first 100 units at 0.10
            (500, Decimal('0.08')),     # next 400 units at 0.08
            (None, Decimal('0.05')),    # everything above 500 at 0.05
        ],
    })

Tiers must start at zero, be strictly increasing and have non-negative
prices. Invalid tier tables raise :class:`.TierValidationError`; referencing a
plan that is not in the table raises :class:`.MissingPlanError`.

Record usage and price it
=========================

.. code-block:: python

    ledger = agate.BillingLedger(price_table)

    ledger.add_usage(agate.UsageRecord('u1', 'acme', 'gold', '2026-01-05', 80))
    ledger.add_usage(agate.UsageRecord('u2', 'acme', 'gold', '2026-01-06', 50))

    ledger.fee_for('u1')        # Decimal('8.00')
    ledger.fee_for('u2')        # starts at 80, so 20 units at 0.10 + 30 at 0.08

    ledger.bill('acme', 'gold', '2026-01')['total']   # Decimal('12.40')

Records are grouped by customer, plan and business month. Inside a group
they are ordered by date and then usage id, so same-day entries are priced
in a stable, reproducible order. A single record can span several tiers: it
then appears once per tier in the per-record table, and its fee is repeated
on each row so the original detail is never lost.

Correct a usage entry
=====================

.. code-block:: python

    ledger.add_usage(agate.UsageRecord('u0', 'acme', 'gold', '2026-01-01', 80))

Adding the back-dated entry reprices every later record in the same
customer, plan and month. The month's bill is recomputed from the records,
not patched by adding the new entry's fee:

.. code-block:: python

    ledger.fee_for('u1')   # Decimal('2.00'): 20 units left in the first tier
    ledger.bill('acme', 'gold', '2026-01')['total']

Changing a record's ``date``, ``customer`` or ``plan`` moves both the old and
the new billing period; :meth:`.BillingLedger.update_usage` returns a
:class:`.Revision` listing exactly which groups were recomputed. A normal
correction never touches unrelated customers, plans or months.

Atomic batches
==============

Pass a sequence of changes to :meth:`.BillingLedger.apply` to apply them
atomically. Both sources -- usage and price-table changes -- are resolved
against the *final* state of the batch:

.. code-block:: python

    ledger.apply([
        {'kind': 'set_plan', 'name': 'silver', 'tiers': [(None, Decimal('0.25'))]},
        {'kind': 'update', 'usage': {
            'usage_id': 'u2', 'customer': 'acme', 'plan': 'silver',
            'date': '2026-01-06', 'quantity': 50,
        }},
    ])

If any plan is missing or any tier table is invalid, the whole batch is
rejected and neither the usage records nor the price table change.

Revise the price table
======================

:meth:`.BillingLedger.set_plan` replaces a plan and reprices every group that
uses it. :meth:`.BillingLedger.replace_price_table` does the same for a whole
table, but only reprices plans whose tiers actually differ.

Snapshots
=========

.. code-block:: python

    snapshot = ledger.snapshot()
    revision = ledger.revision
    ledger.update_usage('u1', quantity=200)

    snapshot.bill('acme', 'gold', '2026-01')                  # unchanged
    ledger.snapshot_at(revision).bill('acme', 'gold', '2026-01')  # also unchanged
    ledger.bill('acme', 'gold', '2026-01')                     # repriced

A :class:`.BillingSnapshot` keeps its own copy of the records and price table,
so previously issued bills remain reproducible after corrections. The ledger
also keeps one automatic snapshot per revision, so :meth:`.BillingLedger.snapshot_at`
can reproduce any earlier bill without having planned ahead.

Result tables
=============

:meth:`.BillingLedger.to_table` returns one row per record and tier with
columns for the record's detail, its cumulative position and the part of the
quantity and fee in each tier. :meth:`.BillingLedger.bills_table` returns one
row per customer, plan and month. Both use :class:`.Native` columns: dates
stay :class:`datetime.date`, identifiers keep their type and amounts stay
exact :class:`decimal.Decimal` values, which also survive ``to_json`` without
being rounded through a ``float``.
