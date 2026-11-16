"""
The billing ledger: usage, price tables and the history of both.

The ledger is the entry point of agate's tiered billing support::

    ledger = agate.BillingLedger(price_table)
    ledger.add_usage(agate.UsageRecord('u1', 'acme', 'gold', '2026-01-05', 80))
    ledger.bill('acme', 'gold', '2026-01-01')  # Decimal('8.00')

Because recomputation is always driven from the usage records themselves,
inserting a back-dated record reprices every later record in the same
customer, plan and business month. Monthly bills are never patched by adding
the fee of the new record alone.

Every method which changes state returns a :class:`Revision` describing what
was recomputed. Ledgers are cheap to snapshot: :meth:`BillingLedger.snapshot`
returns an immutable :class:`BillingSnapshot` whose results are unaffected by
later changes.
"""

from agate.billing.engine import aggregate_bills, allocate, group_key
from agate.billing.tiers import Plan, PriceChange, PriceTable
from agate.billing.usage import DEFAULT_ORDER, UsageChange, UsageRecord
from agate.billing.utils import to_month
from agate.exceptions import BillingError, DuplicateUsageError, MissingPlanError, MissingUsageError


class Revision:
    """
    A record of one applied batch of changes.

    :ivar number: The ledger revision number after the change.
    :ivar price_table: The price table in effect after the change.
    :ivar changed_groups: The ``(customer, plan, period)`` groups that were
        repriced.
    :ivar recomputed_usage_ids: The identifiers of the usage records that
        were repriced as part of those groups.
    :ivar added: Usage ids added by this batch.
    :ivar updated: Usage ids whose record changed.
    :ivar deleted: Usage ids deleted by this batch.
    :ivar reason: ``"usage"`` or ``"price"``.
    """
    __slots__ = [
        '_number', '_price_table', '_changed_groups', '_recomputed_usage_ids',
        '_added', '_updated', '_deleted', '_reason',
    ]

    def __init__(self, number, price_table, changed_groups, recomputed_usage_ids, added, updated, deleted,
                 reason='usage'):
        self._number = number
        self._price_table = price_table
        self._changed_groups = tuple(changed_groups)
        self._recomputed_usage_ids = tuple(recomputed_usage_ids)
        self._added = tuple(added)
        self._updated = tuple(updated)
        self._deleted = tuple(deleted)
        self._reason = reason

    @property
    def number(self):
        """
        The ledger revision number after this change.
        """
        return self._number

    @property
    def price_table(self):
        """
        The price table in effect after this change.
        """
        return self._price_table

    @property
    def changed_groups(self):
        """
        The billing groups that were repriced, as
        ``(customer, plan, period)`` tuples.
        """
        return self._changed_groups

    @property
    def recomputed_usage_ids(self):
        """
        The usage ids that were repriced.
        """
        return self._recomputed_usage_ids

    @property
    def added(self):
        """
        The usage ids added by this change.
        """
        return self._added

    @property
    def updated(self):
        """
        The usage ids updated by this change.
        """
        return self._updated

    @property
    def deleted(self):
        """
        The usage ids deleted by this change.
        """
        return self._deleted

    @property
    def reason(self):
        """
        ``"usage"`` or ``"price"``.
        """
        return self._reason

    def __repr__(self):
        return 'Revision(%r, groups=%r)' % (self._number, list(self._changed_groups))


class BillingSnapshot:
    """
    An immutable view of the ledger at one revision.

    Snapshots are what make corrections auditable. They keep their own copy
    of the usage records and price table, so a bill obtained from a snapshot
    stays exactly as it was even after the ledger is corrected.
    """
    __slots__ = ['_number', '_records', '_price_table', '_ordering']

    def __init__(self, number, records, price_table, ordering):
        self._number = number
        self._records = records
        self._price_table = price_table
        self._ordering = ordering

    @property
    def revision(self):
        """
        The ledger revision captured by this snapshot.
        """
        return self._number

    @property
    def price_table(self):
        """
        The price table captured by this snapshot.
        """
        return self._price_table

    @property
    def records(self):
        """
        The usage records captured by this snapshot.
        """
        return self._records

    def _groups(self):
        groups = {}

        for record in self._records:
            groups.setdefault(group_key(record), []).append(record)

        return groups

    def allocations(self, customer=None, plan=None, period=None):
        """
        Return the per-record allocations in this snapshot.

        Results are restricted to the given customer, plan and/or business
        month, if provided. See :meth:`.BillingLedger.allocations` for the
        shape of each item.
        """
        result = {}

        for key, records in self._groups().items():
            if not _matches(key, customer, plan, period):
                continue

            result[key] = allocate(records, self._price_table.require(key[1]), self._ordering)

        return result

    def bills(self, customer=None, plan=None, period=None):
        """
        Return the monthly bills in this snapshot.
        """
        return aggregate_bills(self.allocations(customer, plan, period), self._price_table)

    def bill(self, customer, plan, period):
        """
        Return one monthly bill, or :code:`None` if the group has no usage.
        """
        key = (customer, plan, to_month(period))

        if key not in self._groups():
            return None

        return self.bills(customer, plan, period)[key]

    def fee_for(self, usage_id):
        """
        Return the fee of one usage record in this snapshot.
        """
        for group in self.allocations().values():
            for item in group:
                if item['record'].usage_id == usage_id:
                    return item['fee']

        raise MissingUsageError('No usage record with id "%s" exists in this snapshot.' % (usage_id,))

    def to_table(self, customer=None, plan=None, period=None):
        """
        Return per-record results as an :class:`.Table` with native types.
        """
        from agate.billing.report import fee_table

        return fee_table(self.allocations(customer, plan, period), self._price_table)

    def bills_table(self, customer=None, plan=None, period=None):
        """
        Return monthly bills as an :class:`.Table` with native types.
        """
        from agate.billing.report import bill_table

        return bill_table(self.bills(customer, plan, period))


class BillingLedger:
    """
    A correctable, progressive tiered billing ledger.

    :param price_table:
        A :class:`.PriceTable`, a mapping of plan name to tiers, or a single
        :class:`.Plan`.
    :param ordering:
        The order of records inside a billing group. Defaults to date and
        then usage id, which is what the tier allocation relies on.
    """
    def __init__(self, price_table=None, ordering=DEFAULT_ORDER):
        self._price_table = price_table if isinstance(price_table, PriceTable) else PriceTable(price_table)
        self._ordering = tuple(ordering)
        self._records = {}
        self._revision = 0
        self._snapshots = [BillingSnapshot(0, (), self._price_table, self._ordering)]

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def price_table(self):
        """
        The current :class:`.PriceTable`.
        """
        return self._price_table

    @property
    def revision(self):
        """
        The current revision number.
        """
        return self._revision

    @property
    def ordering(self):
        """
        The record ordering used inside each billing group.
        """
        return self._ordering

    @property
    def snapshots(self):
        """
        The snapshots kept by this ledger, one per revision, oldest first.

        The ledger keeps an automatic snapshot of every revision, so bills
        issued before a correction can still be reproduced with
        :meth:`snapshot_at`. Snapshots taken explicitly with
        :meth:`snapshot` are included as well.
        """
        return tuple(self._snapshots)

    @property
    def usage_ids(self):
        """
        The identifiers of all usage records, in insertion order.
        """
        return tuple(self._records.keys())

    @property
    def records(self):
        """
        The current usage records as a tuple.
        """
        return tuple(self._records.values())

    def snapshot(self):
        """
        Capture the current ledger state as an immutable
        :class:`.BillingSnapshot`.
        """
        snap = BillingSnapshot(self._revision, self.records, self._price_table, self._ordering)
        self._snapshots.append(snap)

        return snap

    def snapshot_at(self, revision):
        """
        Return the snapshot automatically kept for a past revision.

        The ledger keeps a snapshot of every revision, so a bill that was
        issued before a correction can always be reproduced.

        :param revision:
            A revision number, as reported by :class:`.Revision.number`.
        """
        for snap in self._snapshots:
            if snap.revision == revision:
                return snap

        raise MissingUsageError('No snapshot exists for revision %r.' % (revision,))

    def _record_revision(self, price_table):
        """
        Keep an automatic snapshot of the state just committed.
        """
        self._snapshots.append(
            BillingSnapshot(self._revision, self.records, price_table, self._ordering)
        )

    # ------------------------------------------------------------------
    # Usage
    # ------------------------------------------------------------------
    def add_usage(self, usage):
        """
        Add a usage record.

        :param usage:
            A :class:`.UsageRecord` or a mapping with its fields.
        :returns:
            The :class:`.Revision` describing the recomputation.
        """
        change = UsageChange.add(usage) if isinstance(usage, UsageRecord) else UsageChange('add', usage)

        return self.apply([change])

    def add_usage_many(self, usages):
        """
        Add several usage records atomically.

        If any record is invalid, or the batch contains conflicting
        identifiers, nothing is added.
        """
        return self.apply([UsageChange.add(usage) for usage in usages])

    def update_usage(self, record_id, **values):
        """
        Update a usage record.

        Any of ``customer``, ``plan``, ``date``, ``quantity`` and ``details``
        may be changed. Pass ``usage_id`` to rename the record.

        :returns:
            The :class:`.Revision` describing the recomputation.
        """
        return self.apply([UsageChange.update(self._updated_record(record_id, values), usage_id=record_id)])

    def update_usage_many(self, updates):
        """
        Update several usage records atomically.

        :param updates:
            A sequence of mappings, each of which must contain ``usage_id``.
        """
        records = []

        for values in updates:
            values = dict(values)

            try:
                usage_id = values.pop('usage_id')
            except KeyError:
                raise BillingError('An update mapping requires a "usage_id" key.')

            records.append(self._updated_record(usage_id, values))

        return self.apply([UsageChange.update(record) for record in records])

    def delete_usage(self, usage_id):
        """
        Delete a usage record.

        :returns:
            The :class:`.Revision` describing the recomputation.
        """
        return self.apply([UsageChange.delete(usage_id)])

    def delete_usage_many(self, usage_ids):
        """
        Delete several usage records atomically.
        """
        return self.apply([UsageChange.delete(usage_id) for usage_id in usage_ids])

    def apply(self, changes):
        """
        Validate and apply a batch of usage and price changes atomically.

        Both kinds of change may appear in one batch. They are resolved
        against the *final* state: a usage record may be moved onto a plan
        added by the same batch, and a tier table revision applies to every
        record the batch leaves in that plan. A batch is rejected in its
        entirety -- leaving both the usage and the price table untouched --
        if a referenced plan is missing or a plan's tier table is invalid.

        :param changes:
            A :class:`.UsageChange`, a :class:`.PriceChange`, a mapping, or a
            sequence of any of those.
        :returns:
            A :class:`.Revision` describing the recomputation.
        """
        normalized = self._normalize_changes(changes)

        usage_changes = [change for change in normalized if isinstance(change, UsageChange)]
        price_changes = [change for change in normalized if isinstance(change, PriceChange)]

        staged, added, updated, deleted, touched = self._stage(usage_changes)

        # Validate the staged usage against the final price table before
        # validating the table itself, so a removal that would orphan usage
        # is reported as such, and nothing is committed either way.
        price_table = self._price_table_staged(price_changes, staged)
        changed_plans = self._changed_plans(price_changes)

        self._validate_plans(staged, price_table)

        affected = self._affected_groups(staged, touched, added, updated, changed_plans)

        return self._commit(staged, price_table, affected, added, updated, deleted, changed_plans)

    #: Alias for :meth:`apply`.
    apply_changes = apply

    def _normalize_changes(self, changes):
        if isinstance(changes, (UsageChange, PriceChange, dict, UsageRecord)):
            changes = [changes]

        normalized = []

        for change in changes:
            if isinstance(change, (UsageChange, PriceChange)):
                normalized.append(change)
            elif isinstance(change, UsageRecord):
                normalized.append(UsageChange.add(change))
            elif isinstance(change, dict):
                kind = change.get('kind')

                if kind in ('add', 'update', 'delete'):
                    normalized.append(UsageChange(kind, change.get('usage'), change.get('usage_id')))
                elif kind in ('set_plan', 'remove_plan'):
                    normalized.append(PriceChange(
                        kind, change.get('name'), change.get('tiers'), change.get('revision')
                    ))
                else:
                    raise BillingError('A change mapping requires a valid "kind" key.')
            else:
                raise BillingError('Unrecognized usage change %r.' % (change,))

        return normalized

    def _updated_record(self, usage_id, values):
        try:
            record = self._records[usage_id]
        except KeyError:
            raise MissingUsageError('No usage record with id "%s" exists.' % (usage_id,))

        return record.replace(**values)

    def _stage(self, changes):
        """
        Compute the final state of the ledger after ``changes``.
        """
        staged = dict(self._records)
        touched = set()
        seen_added = set()

        for change in changes:
            if change.kind == 'add':
                usage_id = change.usage.usage_id

                if usage_id in staged or usage_id in seen_added:
                    raise DuplicateUsageError('A usage record with id "%s" already exists.' % (usage_id,))

                staged[usage_id] = change.usage
                seen_added.add(usage_id)
            elif change.kind == 'update':
                usage_id = change.usage_id

                if usage_id not in staged:
                    raise MissingUsageError('No usage record with id "%s" exists.' % (usage_id,))

                record = change.usage

                if record.usage_id != usage_id and (record.usage_id in staged or record.usage_id in seen_added):
                    raise DuplicateUsageError('A usage record with id "%s" already exists.' % (record.usage_id,))

                original = self._records.get(usage_id)

                if original is not None and original != record:
                    touched.add(original)
                elif usage_id in seen_added:
                    # An add followed by an update in the same batch: the
                    # final state is what counts, so the revision reports it
                    # as an add and never as an update.
                    seen_added.discard(usage_id)
                    seen_added.add(record.usage_id)

                del staged[usage_id]
                staged[record.usage_id] = record
            elif change.kind == 'delete':
                usage_id = change.usage_id

                if usage_id not in staged:
                    raise MissingUsageError('No usage record with id "%s" exists.' % (usage_id,))

                if usage_id in self._records:
                    touched.add(self._records[usage_id])

                del staged[usage_id]

        # Classify the net effect against the ledger before the batch, so
        # that an add followed by an update is still an add and an add
        # followed by a delete leaves no trace.
        added = [uid for uid in staged if uid not in self._records]
        updated = [
            uid for uid in staged
            if uid in self._records and staged[uid] != self._records[uid]
        ]
        deleted = [uid for uid in self._records if uid not in staged]

        return staged, added, updated, deleted, touched

    def _price_table_staged(self, changes, staged):
        """
        Compute the price table after ``changes`` without committing it.

        Invalid tiers, a removal that would orphan usage, or a rename onto an
        existing plan rejects the batch here, before the ledger or the price
        table is touched.
        """
        if not changes:
            return self._price_table

        table = self._price_table
        final_names = set()

        for change in changes:
            if change.kind == 'set_plan':
                existing = table.get(change.name)
                revision = change.revision

                if revision is None:
                    revision = existing.revision + 1 if existing is not None else 1

                table = table.with_plan(Plan(change.name, change.tiers, revision=revision))
                final_names.add(change.name)
            else:
                if change.name not in table:
                    raise MissingPlanError('No plan named "%s" exists in the price table.' % (change.name,))

                table = table.without(change.name)

        for record in staged.values():
            if record.plan not in table:
                raise MissingPlanError(
                    'Plan "%s" would be removed while usage "%s" still refers to it.'
                    % (record.plan, record.usage_id)
                )

        return table

    def _changed_plans(self, changes):
        """
        The plans whose tiers actually differ after ``changes``.
        """
        if not changes:
            return set()

        table = self._price_table
        changed = set()

        for change in changes:
            if change.kind == 'set_plan':
                existing = table.get(change.name)

                if existing is None:
                    # A new plan has no existing groups to reprice.
                    table = table.with_plan(Plan(change.name, change.tiers))
                    continue

                new_plan = Plan(change.name, change.tiers, revision=existing.revision)

                if new_plan.tiers != existing.tiers:
                    changed.add(change.name)

                table = table.with_plan(new_plan)
            else:
                changed.add(change.name)
                table = table.without(change.name)

        return changed

    def _validate_plans(self, staged, price_table=None):
        """
        Validate every plan referenced by the staged ledger.

        A single missing plan rejects the whole batch. Plans are validated
        when they are constructed, but the table is checked again so that a
        stale or hand-built table can not slip through.
        """
        price_table = price_table or self._price_table

        for name, plan in price_table.plans.items():
            Plan(plan.name, plan.tiers, revision=plan.revision)

        for record in staged.values():
            if record.plan not in price_table:
                raise MissingPlanError('No plan named "%s" exists in the price table.' % (record.plan,))

    def _affected_groups(self, staged, touched, added, updated, changed_plans=None):
        """
        Determine which billing groups must be repriced.

        Only groups whose records actually changed are included: a normal
        correction never touches other customers, plans or months. Both the
        origin and destination groups are included, so moving a record to a
        different customer, plan or date reprices both the old and the new
        billing period. Groups priced by a plan whose tiers changed are
        included as well.
        """
        affected = {group_key(record) for record in touched}

        for usage_id in list(added) + list(updated):
            affected.add(group_key(staged[usage_id]))

        if changed_plans:
            for usage_id, record in staged.items():
                if record.plan in changed_plans:
                    affected.add(group_key(record))

        return affected

    def _commit(self, staged, price_table, affected, added, updated, deleted, changed_plans=None):
        self._records = staged
        self._price_table = price_table
        self._revision += 1

        # Only the affected billing periods are repriced. Every other group
        # is left alone, which is what makes an ordinary correction cheap:
        # the work is proportional to the records in the touched periods,
        # not to the size of the ledger.
        recomputed = []

        for group, records in self._groups_for(affected).items():
            allocations = allocate(records, self._price_table.require(group[1]), self._ordering)
            recomputed.extend(item['record'].usage_id for item in allocations)

        revision = Revision(
            self._revision,
            self._price_table,
            sorted(affected, key=lambda key: (str(key[0]), str(key[1]), key[2])),
            recomputed,
            added,
            updated,
            deleted,
            reason='price' if changed_plans and not (added or updated or deleted) else 'usage',
        )

        self._record_revision(self._price_table)

        return revision

    def _groups_for(self, keys):
        groups = {}

        for record in self._records.values():
            group = group_key(record)

            if group in keys:
                groups.setdefault(group, []).append(record)

        return groups

    def _all_groups(self):
        groups = {}

        for record in self._records.values():
            groups.setdefault(group_key(record), []).append(record)

        return groups

    # ------------------------------------------------------------------
    # Prices
    # ------------------------------------------------------------------
    def set_plan(self, name, tiers, revision=None):
        """
        Add or replace a plan and reprice every affected group.

        :param name:
            The plan name.
        :param tiers:
            The new tiers. They are validated before anything is changed; an
            invalid tier table rejects the change entirely.
        :param revision:
            An optional new revision number. Defaults to the previous
            revision plus one.
        """
        return self.apply([PriceChange.set_plan(name, tiers, revision)])

    def remove_plan(self, name):
        """
        Remove a plan. Rejected if any usage record still refers to it.
        """
        return self.apply([PriceChange.remove_plan(name)])

    def replace_price_table(self, price_table):
        """
        Replace the entire price table and reprice every group whose plan
        tiers changed.

        The table is validated first. If any plan is invalid or a usage
        record would be left without a plan, nothing changes.
        """
        if not isinstance(price_table, PriceTable):
            price_table = PriceTable(price_table)

        for plan in price_table.plans.values():
            Plan(plan.name, plan.tiers, revision=plan.revision)

        for record in self._records.values():
            if record.plan not in price_table:
                raise MissingPlanError(
                    'Replacing the price table would leave usage "%s" without a plan "%s".'
                    % (record.usage_id, record.plan)
                )

        old_table = self._price_table
        self._price_table = price_table

        changed_plans = {
            name for name in price_table.plan_names
            if old_table.get(name) is None or old_table.get(name).tiers != price_table.get(name).tiers
        }

        if not changed_plans:
            self._revision += 1
            self._record_revision(self._price_table)

            return Revision(self._revision, self._price_table, (), (), (), (), (), reason='price')

        return self._reprice(changed_plans, reason='price')

    def _reprice(self, plans, reason):
        affected = {
            group for group in self._all_groups()
            if group[1] in plans
        }

        self._revision += 1
        recomputed = []

        for group, records in self._groups_for(affected).items():
            allocations = allocate(records, self._price_table.require(group[1]), self._ordering)
            recomputed.extend(item['record'].usage_id for item in allocations)

        revision = Revision(
            self._revision,
            self._price_table,
            sorted(affected, key=lambda key: (str(key[0]), str(key[1]), key[2])),
            recomputed,
            (),
            (),
            (),
            reason=reason,
        )

        self._record_revision(self._price_table)

        return revision

    # ------------------------------------------------------------------
    # Results
    # ------------------------------------------------------------------
    def allocations(self, customer=None, plan=None, period=None):
        """
        Compute the per-record allocations of the current ledger.

        :returns:
            A dictionary mapping ``(customer, plan, period)`` to a tuple of
            allocation dictionaries. Each has ``record``, ``start``, ``end``,
            ``quantity``, ``pieces`` and ``fee``. A piece has ``tier_index``,
            ``tier_lower``, ``tier_upper``, ``quantity``, ``price`` and
            ``amount``.
        """
        result = {}

        for key, records in self._all_groups().items():
            if not _matches(key, customer, plan, period):
                continue

            result[key] = allocate(records, self._price_table.require(key[1]), self._ordering)

        return result

    def bills(self, customer=None, plan=None, period=None):
        """
        Compute the monthly bills of the current ledger.

        :returns:
            A dictionary mapping ``(customer, plan, period)`` to a bill with
            ``record_count``, ``quantity``, ``total`` and per-tier ``tiers``.
        """
        return aggregate_bills(self.allocations(customer, plan, period), self._price_table)

    def bill(self, customer, plan, period):
        """
        Return one monthly bill, or :code:`None` if the group has no usage.
        """
        key = (customer, plan, to_month(period))

        if key not in self._all_groups():
            return None

        return self.bills(customer, plan, period)[key]

    def fee_for(self, usage_id):
        """
        Return the exact fee of one usage record.
        """
        for group in self.allocations().values():
            for item in group:
                if item['record'].usage_id == usage_id:
                    return item['fee']

        raise MissingUsageError('No usage record with id "%s" exists.' % (usage_id,))

    def position_for(self, usage_id):
        """
        Return the cumulative position of one usage record.

        :returns:
            A dictionary with ``customer``, ``plan``, ``period``, ``start``,
            ``end`` and ``fee``.
        """
        for key, group in self.allocations().items():
            for item in group:
                if item['record'].usage_id == usage_id:
                    return {
                        'customer': key[0],
                        'plan': key[1],
                        'period': key[2],
                        'start': item['start'],
                        'end': item['end'],
                        'fee': item['fee'],
                    }

        raise MissingUsageError('No usage record with id "%s" exists.' % (usage_id,))

    def to_table(self, customer=None, plan=None, period=None):
        """
        Return per-record results as an :class:`.Table`.

        Columns are ``usage_id``, ``customer``, ``plan``, ``date``,
        ``quantity``, ``period``, ``position_start``, ``position_end``,
        ``tier_index``, ``tier_lower``, ``tier_upper``, ``tier_price``,
        ``tier_quantity``, ``amount`` and ``fee``. A record that spans more
        than one tier produces one row per tier, so the sum of ``amount`` is
        the month's bill and the record's original detail is preserved on
        every row.
        """
        from agate.billing.report import fee_table

        return fee_table(self.allocations(customer, plan, period), self._price_table)

    def bills_table(self, customer=None, plan=None, period=None):
        """
        Return one row per customer, plan and month as an :class:`.Table`.
        """
        from agate.billing.report import bill_table

        return bill_table(self.bills(customer, plan, period))

    def tier_table(self):
        """
        Return the tier price table as an :class:`.Table`.
        """
        return self._price_table.to_table()

    def __len__(self):
        return len(self._records)

    def __contains__(self, usage_id):
        return usage_id in self._records

    def __repr__(self):
        return 'BillingLedger(revision=%r, records=%r, plans=%r)' % (
            self._revision,
            len(self._records),
            list(self._price_table.plan_names),
        )


def _matches(key, customer, plan, period):
    if customer is not None and key[0] != customer:
        return False

    if plan is not None and key[1] != plan:
        return False

    if period is not None and key[2] != to_month(period):
        return False

    return True
