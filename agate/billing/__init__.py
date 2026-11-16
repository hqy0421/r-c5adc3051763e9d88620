"""
Correctable, progressive tiered billing.

This package adds a small, self-contained billing engine to agate. It is
useful whenever a price is graduated: the first units a customer uses in a
month cost one price, the next units another, and so on.

The core ideas are:

* A :class:`.PriceTable` holds named :class:`.Plan` objects. Each plan is a
  contiguous, ascending list of :class:`.Tier` objects.
* A :class:`.UsageRecord` is one metered entry. Records are immutable.
* A :class:`.BillingLedger` stores usage records and the price table. It
  groups records by customer, plan and business month, orders each group by
  date and then usage id, and charges only the part of each record that falls
  inside each tier.

Crucially, the ledger keeps the usage records themselves, not just monthly
totals. Monthly totals can not tell you which tiers each record actually
used, so they can not be corrected without guessing. With the records in
hand, a back-dated entry, a changed customer, plan or date, or a revised
price table can be repriced exactly, and only the affected billing periods
are recomputed.

Usage and price changes are applied as atomic batches: every change is
validated against the *final* state of the batch, and an illegal tier table
or a missing plan rejects the whole batch without changing anything.

Snapshots (:meth:`.BillingLedger.snapshot`) capture an immutable view of the
ledger so previously issued bills remain reproducible after corrections.
"""

from agate.billing.data_types import Native
from agate.billing.engine import aggregate_bills, allocate, allocate_many, group_key, order_records, sort_key
from agate.billing.ledger import BillingLedger, BillingSnapshot, Revision
from agate.billing.report import BILL_COLUMNS, FEE_COLUMNS, bill_rows, bill_table, fee_rows, fee_table
from agate.billing.tiers import Plan, PriceChange, PriceTable, Tier
from agate.billing.usage import DEFAULT_ORDER, UsageChange, UsageRecord
from agate.exceptions import (BillingError, DuplicateUsageError, MissingPlanError, MissingUsageError,
                              TierValidationError)
