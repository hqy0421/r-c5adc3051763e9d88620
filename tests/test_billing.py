from datetime import date
from decimal import Decimal

import agate
from agate.billing.utils import to_decimal
from agate.exceptions import (BillingError, DuplicateUsageError, MissingPlanError, MissingUsageError,
                              TierValidationError)
from agate.testcase import AgateTestCase

GOLD = (
    (100, Decimal('0.10')),
    (500, Decimal('0.08')),
    (None, Decimal('0.05')),
)


def make_ledger():
    return agate.BillingLedger(agate.PriceTable({'gold': GOLD}))


class TestTiers(AgateTestCase):
    def test_plan_normalization(self):
        plan = agate.Plan('gold', GOLD)

        self.assertEqual(len(plan.tiers), 3)
        self.assertEqual(plan.tiers[0].upper, Decimal('100'))
        self.assertEqual(plan.tiers[0].price, Decimal('0.10'))
        self.assertIsNone(plan.tiers[2].upper)
        self.assertEqual(plan.lower_bound(1), Decimal('100'))

    def test_plan_accepts_explicit_bounds(self):
        plan = agate.Plan('gold', [
            (0, 100, '0.10'),
            (100, 500, '0.08'),
            (500, None, '0.05'),
        ])

        self.assertEqual(plan.tiers[1].upper, Decimal('500'))

    def test_plan_accepts_mappings(self):
        plan = agate.Plan('gold', [{'upper': 100, 'price': '0.1'}, {'price': '0.05'}])

        self.assertEqual(plan.tiers[1].price, Decimal('0.05'))

    def test_finite_final_tier(self):
        plan = agate.Plan('flat', [(100, Decimal('0.10')), (200, Decimal('0.05'))])

        ledger = agate.BillingLedger(agate.PriceTable({'flat': plan}))
        ledger.add_usage({'usage_id': 1, 'customer': 'c', 'plan': 'flat', 'date': '2026-01-01', 'quantity': 350})

        self.assertEqual(ledger.fee_for(1), Decimal('22.50'))

    def test_prices_are_exact(self):
        plan = agate.Plan('p', [(None, '0.1')])
        record = agate.UsageRecord('u', 'c', 'p', '2026-01-01', 3)
        ledger = agate.BillingLedger(agate.PriceTable({'p': plan}))
        ledger.add_usage(record)

        self.assertEqual(ledger.fee_for('u'), Decimal('0.3'))

    def test_high_precision_multiplication(self):
        plan = agate.Plan('p', [(None, '0.0000000000000000000000000000001')])
        ledger = agate.BillingLedger(agate.PriceTable({'p': plan}))
        ledger.add_usage({'usage_id': 'u', 'customer': 'c', 'plan': 'p', 'date': '2026-01-01', 'quantity': 3})

        self.assertEqual(ledger.fee_for('u'), Decimal('0.0000000000000000000000000000003'))

    def test_invalid_tiers(self):
        bad_tables = [
            [],
            [(None, '0.1'), (10, '0.2')],
            [(10, '0.1'), (5, '0.2')],
            [(-5, '0.1')],
            [(10, '-0.1')],
            [(0, '0.1')],
        ]

        for tiers in bad_tables:
            with self.assertRaises(TierValidationError):
                agate.Plan('bad', tiers)

    def test_plan_requires_name(self):
        with self.assertRaises(TierValidationError):
            agate.Plan(None, GOLD)

    def test_zero_tier_is_rejected(self):
        with self.assertRaises(TierValidationError):
            agate.Plan('bad', [(0, '0.1')])

    def test_price_table_from_mapping(self):
        table = agate.PriceTable({'gold': GOLD})

        self.assertIn('gold', table)
        self.assertEqual(table['gold'].tiers[0].price, Decimal('0.10'))

    def test_missing_plan(self):
        table = agate.PriceTable({'gold': GOLD})

        with self.assertRaises(MissingPlanError):
            table.require('nope')


class TestUsage(AgateTestCase):
    def test_record_keeps_native_types(self):
        record = agate.UsageRecord(1, 'acme', 'gold', date(2026, 1, 5), 80, {'ref': 'x'})

        self.assertIs(type(record.usage_id), int)
        self.assertEqual(record.date, date(2026, 1, 5))
        self.assertIs(type(record.date), date)
        self.assertEqual(record.quantity, Decimal('80'))

    def test_negative_quantity_rejected(self):
        with self.assertRaises(BillingError):
            agate.UsageRecord('u', 'c', 'p', '2026-01-01', -1)

    def test_boolean_quantity_rejected(self):
        with self.assertRaises(BillingError):
            agate.UsageRecord('u', 'c', 'p', '2026-01-01', True)

    def test_missing_id_rejected(self):
        with self.assertRaises(BillingError):
            agate.UsageRecord(None, 'c', 'p', '2026-01-01', 1)

    def test_replace(self):
        record = agate.UsageRecord('u', 'c', 'p', '2026-01-01', 1)
        replaced = record.replace(quantity=2)

        self.assertEqual(replaced.quantity, Decimal('2'))
        self.assertEqual(record.quantity, Decimal('1'))


class TestAllocation(AgateTestCase):
    def setUp(self):
        self.ledger = make_ledger()

    def add(self, usage_id, quantity, day=5, customer='acme', plan='gold'):
        return self.ledger.add_usage({
            'usage_id': usage_id,
            'customer': customer,
            'plan': plan,
            'date': date(2026, 1, day),
            'quantity': quantity,
        })

    def test_single_tier(self):
        self.add('u1', 80)

        self.assertEqual(self.ledger.fee_for('u1'), Decimal('8.00'))

    def test_record_spans_tiers(self):
        self.add('u1', 400)

        self.assertEqual(self.ledger.fee_for('u1'), Decimal('34.00'))

        rows = [tuple(row) for row in self.ledger.to_table().rows]

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][12], Decimal('100'))   # tier_quantity
        self.assertEqual(rows[0][13], Decimal('10.00'))  # amount
        self.assertEqual(rows[1][12], Decimal('300'))
        self.assertEqual(rows[1][13], Decimal('24.00'))
        self.assertEqual(rows[0][14], Decimal('34.00'))  # fee repeats

    def test_cumulative_boundary_hits_next_tier(self):
        self.add('u1', 100)
        self.add('u2', 1)

        self.assertEqual(self.ledger.fee_for('u2'), Decimal('0.08'))
        self.assertEqual(self.ledger.position_for('u2')['start'], Decimal('100'))

    def test_same_day_ordered_by_usage_id(self):
        self.add('u10', 100, day=5)
        self.add('u2', 100, day=5)

        # "u2" sorts before "u10" naturally, so it fills the first tier.
        self.assertEqual(self.ledger.fee_for('u2'), Decimal('10.00'))
        self.assertEqual(self.ledger.fee_for('u10'), Decimal('8.00'))

        # Cross the first boundary with the second record.
        self.add('u3', 1, day=6)

        self.assertEqual(self.ledger.fee_for('u3'), Decimal('0.08'))

    def test_numeric_usage_ids_sort_numerically(self):
        self.ledger.add_usage({'usage_id': 10, 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 100})
        self.ledger.add_usage({'usage_id': 2, 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 100})

        self.assertEqual(self.ledger.position_for(2)['start'], Decimal('0'))
        self.assertEqual(self.ledger.position_for(10)['start'], Decimal('100'))

    def test_groups_are_separated(self):
        self.add('a', 100, customer='alice')
        self.add('b', 100, customer='bob')
        self.add('c', 100, day=5)
        self.ledger.add_usage({
            'usage_id': 'd', 'customer': 'acme', 'plan': 'gold', 'date': '2026-02-01', 'quantity': 100,
        })

        for usage_id in ('a', 'b', 'c', 'd'):
            self.assertEqual(self.ledger.fee_for(usage_id), Decimal('10.00'))

    def test_zero_quantity(self):
        self.add('u1', 0)

        self.assertEqual(self.ledger.fee_for('u1'), Decimal('0'))

        rows = self.ledger.to_table().rows

        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]['tier_index'])
        self.assertEqual(rows[0]['amount'], Decimal('0'))

    def test_backdated_usage_reprices_later_records(self):
        self.add('u1', 80, day=5)
        self.assertEqual(self.ledger.fee_for('u1'), Decimal('8.00'))

        revision = self.ledger.add_usage({
            'usage_id': 'u0', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 80,
        })

        self.assertEqual(sorted(revision.recomputed_usage_ids), ['u0', 'u1'])
        self.assertEqual(self.ledger.fee_for('u0'), Decimal('8.00'))
        # u1 now starts at 80: 20 units remain in the first tier and 60
        # units fall into the second.
        self.assertEqual(self.ledger.fee_for('u1'), Decimal('6.80'))

    def test_monthly_bill_reprices_fully(self):
        self.add('u1', 80, day=5)
        self.add('u2', 50, day=6)

        before = self.ledger.bill('acme', 'gold', '2026-01')
        self.assertEqual(before['total'], Decimal('12.40'))

        self.ledger.add_usage({
            'usage_id': 'u0', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 100,
        })

        after = self.ledger.bill('acme', 'gold', '2026-01')

        # Adding 10.00 for u0 alone would be wrong: every later record has
        # moved into the second tier.
        self.assertEqual(after['quantity'], Decimal('230'))
        self.assertEqual(after['total'], Decimal('20.40'))
        self.assertEqual(after['record_count'], 3)

        tiers = {tier['tier_index']: tier for tier in after['tiers']}
        self.assertEqual(tiers[0]['quantity'], Decimal('100'))
        self.assertEqual(tiers[1]['quantity'], Decimal('130'))

    def test_bill_period_accepts_date(self):
        self.add('u1', 80)

        self.assertEqual(self.ledger.bill('acme', 'gold', date(2026, 1, 1))['total'], Decimal('8.00'))
        self.assertIsNone(self.ledger.bill('acme', 'gold', '2025-12'))
        self.assertIsNone(self.ledger.bill('nobody', 'gold', '2026-01'))


class TestCorrections(AgateTestCase):
    def setUp(self):
        self.ledger = make_ledger()
        ledger = self.ledger
        ledger.add_usage({'usage_id': 'u1', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-05',
                          'quantity': 80})
        ledger.add_usage({'usage_id': 'u2', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-06',
                          'quantity': 50})
        ledger.add_usage({'usage_id': 'f1', 'customer': 'acme', 'plan': 'gold', 'date': '2026-02-05',
                          'quantity': 100})

    def test_change_quantity_reprices_group(self):
        revision = self.ledger.update_usage('u1', quantity=200)

        self.assertEqual(revision.changed_groups, (('acme', 'gold', '2026-01'),))
        self.assertEqual(sorted(revision.recomputed_usage_ids), ['u1', 'u2'])
        self.assertEqual(self.ledger.fee_for('u1'), Decimal('18.00'))
        self.assertEqual(self.ledger.fee_for('u2'), Decimal('4.00'))

    def test_change_date_moves_between_periods(self):
        revision = self.ledger.update_usage('u1', date='2026-02-01')

        self.assertEqual(
            sorted(revision.changed_groups),
            [('acme', 'gold', '2026-01'), ('acme', 'gold', '2026-02')],
        )
        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('5.00'))
        # u1 moves to 2026-02-01 and sorts before f1 (2026-02-05): it uses
        # 80 units of the first tier, so f1 now spans the tier boundary.
        self.assertEqual(self.ledger.fee_for('u1'), Decimal('8.00'))
        self.assertEqual(self.ledger.fee_for('f1'), Decimal('8.40'))
        self.assertEqual(
            self.ledger.bill('acme', 'gold', '2026-02')['total'],
            Decimal('16.40'),
        )

    def test_change_customer_moves_between_groups(self):
        revision = self.ledger.update_usage('u2', customer='other')

        self.assertEqual(
            sorted(revision.changed_groups),
            [('acme', 'gold', '2026-01'), ('other', 'gold', '2026-01')],
        )
        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('8.00'))
        self.assertEqual(self.ledger.bill('other', 'gold', '2026-01')['total'], Decimal('5.00'))

    def test_change_plan_moves_between_groups(self):
        self.ledger.set_plan('silver', [(None, Decimal('0.25'))])
        revision = self.ledger.update_usage('u1', plan='silver')

        self.assertEqual(
            sorted(revision.changed_groups),
            [('acme', 'gold', '2026-01'), ('acme', 'silver', '2026-01')],
        )
        self.assertEqual(self.ledger.bill('acme', 'silver', '2026-01')['total'], Decimal('20.00'))

    def test_ordinary_correction_does_not_touch_other_periods(self):
        revision = self.ledger.update_usage('u1', quantity=10)

        self.assertEqual(revision.changed_groups, (('acme', 'gold', '2026-01'),))
        self.assertNotIn('f1', revision.recomputed_usage_ids)

    def test_delete_usage_reprices(self):
        revision = self.ledger.delete_usage('u1')

        self.assertEqual(revision.changed_groups, (('acme', 'gold', '2026-01'),))
        self.assertEqual(self.ledger.fee_for('u2'), Decimal('5.00'))

    def test_delete_missing_usage(self):
        with self.assertRaises(MissingUsageError):
            self.ledger.delete_usage('nope')

    def test_update_missing_usage(self):
        with self.assertRaises(MissingUsageError):
            self.ledger.update_usage('nope', quantity=1)

    def test_rename_usage(self):
        self.ledger.update_usage('u2', usage_id='u2b')

        self.assertIn('u2b', self.ledger)
        self.assertNotIn('u2', self.ledger)

    def test_rename_onto_existing_id_rejected(self):
        with self.assertRaises(DuplicateUsageError):
            self.ledger.update_usage('u2', usage_id='u1')

    def test_duplicate_add_rejected(self):
        with self.assertRaises(DuplicateUsageError):
            self.ledger.add_usage({'usage_id': 'u1', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-05',
                                   'quantity': 1})


class TestPriceRevisions(AgateTestCase):
    def setUp(self):
        self.ledger = make_ledger()
        self.ledger.add_usage({'usage_id': 'u1', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-05',
                               'quantity': 80})
        self.ledger.add_usage({'usage_id': 'u2', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-06',
                               'quantity': 150})

    def test_revising_a_plan_reprices_its_groups(self):
        revision = self.ledger.set_plan('gold', [(None, Decimal('0.20'))])

        self.assertEqual(revision.changed_groups, (('acme', 'gold', '2026-01'),))
        self.assertEqual(revision.reason, 'price')
        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('46.00'))
        self.assertEqual(self.ledger.price_table['gold'].revision, 2)

    def test_plan_revision_can_be_explicit(self):
        self.ledger.set_plan('gold', GOLD, revision=7)

        self.assertEqual(self.ledger.price_table['gold'].revision, 7)

    def test_add_plan_does_not_reprice_existing_groups(self):
        revision = self.ledger.set_plan('silver', [(None, Decimal('0.20'))])

        self.assertEqual(revision.changed_groups, ())
        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('20.40'))

    def test_invalid_revision_rejected(self):
        with self.assertRaises(TierValidationError):
            self.ledger.set_plan('gold', [(100, Decimal('0.1')), (50, Decimal('0.2'))])

        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('20.40'))

    def test_remove_plan_in_use_rejected(self):
        with self.assertRaises(MissingPlanError):
            self.ledger.remove_plan('gold')

        self.assertIn('gold', self.ledger.price_table)

    def test_remove_unused_plan(self):
        self.ledger.set_plan('silver', [(None, Decimal('0.20'))])
        self.ledger.remove_plan('silver')

        self.assertNotIn('silver', self.ledger.price_table)

    def test_replace_price_table_reprices_changed_plans(self):
        revision = self.ledger.replace_price_table(agate.PriceTable({'gold': [(None, Decimal('0.01'))]}))

        self.assertEqual(revision.changed_groups, (('acme', 'gold', '2026-01'),))
        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('2.30'))

    def test_replace_price_table_rejects_missing_plan(self):
        with self.assertRaises(MissingPlanError):
            self.ledger.replace_price_table(agate.PriceTable({'silver': [(None, Decimal('0.01'))]}))

        self.assertIn('gold', self.ledger.price_table)
        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('20.40'))

    def test_replace_price_table_rejects_invalid_plan(self):
        with self.assertRaises(TierValidationError):
            self.ledger.replace_price_table({'gold': [(100, '0.1'), (10, '0.2')]})

        self.assertEqual(self.ledger.bill('acme', 'gold', '2026-01')['total'], Decimal('20.40'))

    def test_zero_change_replacement(self):
        revision = self.ledger.replace_price_table({'gold': GOLD})

        self.assertEqual(revision.changed_groups, ())


class TestAtomicBatches(AgateTestCase):
    def setUp(self):
        self.ledger = make_ledger()

    def test_missing_plan_rejects_whole_batch(self):
        with self.assertRaises(MissingPlanError):
            self.ledger.add_usage_many([
                {'usage_id': 'a', 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 1},
                {'usage_id': 'b', 'customer': 'c', 'plan': 'nope', 'date': '2026-01-01', 'quantity': 1},
            ])

        self.assertEqual(self.ledger.usage_ids, ())
        self.assertEqual(self.ledger.revision, 0)

    def test_duplicate_in_batch_rejects_whole_batch(self):
        with self.assertRaises(DuplicateUsageError):
            self.ledger.add_usage_many([
                {'usage_id': 'a', 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 1},
                {'usage_id': 'a', 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 1},
            ])

        self.assertEqual(self.ledger.usage_ids, ())

    def test_final_state_wins_for_same_record(self):
        revision = self.ledger.apply([
            {'kind': 'add', 'usage': {'usage_id': 'a', 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01',
                                      'quantity': 10}},
            {'kind': 'update', 'usage': {'usage_id': 'a', 'customer': 'c', 'plan': 'gold',
                                         'date': '2026-01-01', 'quantity': 90}},
        ])

        self.assertEqual(revision.added, ('a',))
        self.assertEqual(revision.updated, ())
        self.assertEqual(self.ledger.fee_for('a'), Decimal('9.00'))

    def test_add_then_delete_leaves_no_trace(self):
        revision = self.ledger.apply([
            {'kind': 'add', 'usage': {'usage_id': 'a', 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01',
                                      'quantity': 10}},
            {'kind': 'delete', 'usage_id': 'a'},
        ])

        self.assertEqual(revision.added, ())
        self.assertEqual(revision.deleted, ())
        self.assertEqual(self.ledger.usage_ids, ())

    def test_usage_and_price_change_in_one_batch(self):
        revision = self.ledger.apply([
            {'kind': 'set_plan', 'name': 'silver', 'tiers': [(None, Decimal('0.20'))]},
            {'kind': 'add', 'usage': {'usage_id': 'a', 'customer': 'c', 'plan': 'silver',
                                      'date': '2026-01-01', 'quantity': 50}},
        ])

        self.assertEqual(revision.reason, 'usage')
        self.assertEqual(self.ledger.fee_for('a'), Decimal('10.00'))
        self.assertIn('silver', self.ledger.price_table)

    def test_invalid_price_change_rejects_usage_change(self):
        with self.assertRaises(TierValidationError):
            self.ledger.apply([
                {'kind': 'add', 'usage': {'usage_id': 'a', 'customer': 'c', 'plan': 'gold',
                                          'date': '2026-01-01', 'quantity': 1}},
                {'kind': 'set_plan', 'name': 'gold', 'tiers': [(100, '0.1'), (10, '0.2')]},
            ])

        self.assertEqual(self.ledger.usage_ids, ())
        self.assertEqual(self.ledger.price_table['gold'].tiers[0].upper, Decimal('100'))

    def test_update_final_state_validates_moved_plan(self):
        self.ledger.set_plan('silver', [(None, Decimal('0.20'))])
        self.ledger.add_usage({'usage_id': 'a', 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01',
                               'quantity': 10})

        with self.assertRaises(MissingPlanError):
            self.ledger.apply([
                {'kind': 'update', 'usage': {'usage_id': 'a', 'customer': 'c', 'plan': 'silver',
                                             'date': '2026-01-01', 'quantity': 10}},
                {'kind': 'remove_plan', 'name': 'silver'},
            ])

        self.assertIn('silver', self.ledger.price_table)
        self.assertEqual(self.ledger.records[0].plan, 'gold')

    def test_mapping_changes(self):
        revision = self.ledger.apply({'kind': 'add', 'usage': {
            'usage_id': 'a', 'customer': 'c', 'plan': 'gold', 'date': '2026-01-01', 'quantity': 1,
        }})

        self.assertEqual(revision.added, ('a',))

    def test_unknown_change_kind(self):
        with self.assertRaises(BillingError):
            self.ledger.apply([{'kind': 'bogus'}])


class TestSnapshots(AgateTestCase):
    def setUp(self):
        self.ledger = make_ledger()
        self.ledger.add_usage({'usage_id': 'u1', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-05',
                               'quantity': 80})

    def test_snapshot_is_immutable(self):
        snapshot = self.ledger.snapshot()

        self.ledger.add_usage({'usage_id': 'u0', 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-01',
                               'quantity': 80})
        self.ledger.set_plan('gold', [(None, Decimal('1'))])

        self.assertEqual(snapshot.bill('acme', 'gold', '2026-01')['total'], Decimal('8.00'))
        self.assertEqual(snapshot.fee_for('u1'), Decimal('8.00'))
        self.assertEqual(snapshot.revision, 1)

    def test_snapshot_tables(self):
        snapshot = self.ledger.snapshot()

        self.assertEqual(len(snapshot.to_table().rows), 1)
        self.assertEqual(len(snapshot.bills_table().rows), 1)

    def test_snapshot_missing_usage(self):
        snapshot = self.ledger.snapshot()

        with self.assertRaises(MissingUsageError):
            snapshot.fee_for('nope')

    def test_snapshots_are_tracked(self):
        self.ledger.snapshot()
        self.ledger.snapshot()

        self.assertEqual(len(self.ledger.snapshots), 4)  # rev 0, rev 1 and two explicit

    def test_every_revision_keeps_a_snapshot(self):
        first = self.ledger.revision
        self.ledger.update_usage('u1', quantity=400)
        second = self.ledger.revision

        self.assertEqual(self.ledger.snapshot_at(first).fee_for('u1'), Decimal('8.00'))
        self.assertEqual(self.ledger.snapshot_at(second).fee_for('u1'), Decimal('34.00'))
        self.assertEqual(self.ledger.snapshot_at(first).bill('acme', 'gold', '2026-01')['total'], Decimal('8.00'))

    def test_snapshot_at_missing_revision(self):
        with self.assertRaises(MissingUsageError):
            self.ledger.snapshot_at(99)


class TestResultTables(AgateTestCase):
    def setUp(self):
        self.ledger = make_ledger()
        self.ledger.add_usage({'usage_id': 7, 'customer': 'acme', 'plan': 'gold', 'date': '2026-01-05',
                               'quantity': 400, 'details': {'source': 'api'}})

    def test_native_types_are_preserved(self):
        table = self.ledger.to_table()

        self.assertColumnNames(table, agate.billing.FEE_COLUMNS)
        self.assertColumnTypes(table, [agate.Native for _ in agate.billing.FEE_COLUMNS])

        row = table.rows[0]
        self.assertIs(type(row['usage_id']), int)
        self.assertIs(type(row['date']), date)
        self.assertIs(type(row['quantity']), Decimal)
        self.assertIs(type(row['amount']), Decimal)

    def test_decimal_precision_survives_json(self):
        import io
        import json

        output = io.StringIO()
        self.ledger.to_table().to_json(output)

        rows = json.loads(output.getvalue())

        self.assertEqual(rows[0]['amount'], '10')
        self.assertEqual(rows[1]['amount'], '24')
        self.assertEqual(rows[0]['date'], '2026-01-05')
        self.assertIs(type(rows[0]['usage_id']), int)

    def test_bill_table(self):
        table = self.ledger.bills_table()

        self.assertColumnNames(table, agate.billing.BILL_COLUMNS)
        self.assertEqual(table.rows[0]['total'], Decimal('34.00'))
        self.assertEqual(table.rows[0]['record_count'], 1)

    def test_tier_table(self):
        table = self.ledger.tier_table()

        self.assertEqual(len(table.rows), 3)
        self.assertEqual(table.rows[2]['upper'], None)
        self.assertEqual(table.rows[2]['price'], Decimal('0.05'))

    def test_allocations_can_be_filtered(self):
        self.ledger.add_usage({'usage_id': 'x', 'customer': 'other', 'plan': 'gold', 'date': '2026-01-05',
                               'quantity': 1})

        allocations = self.ledger.allocations(customer='acme')

        self.assertEqual(list(allocations), [('acme', 'gold', '2026-01')])
        self.assertEqual(len(self.ledger.to_table(period='2026-01').rows), 3)

    def test_details_are_preserved_on_records(self):
        record = [r for r in self.ledger.records if r.usage_id == 7][0]

        self.assertEqual(record.details, (('source', 'api'),))


class TestUtilities(AgateTestCase):
    def test_to_month(self):
        from agate.billing.utils import to_month

        self.assertEqual(to_month('2026-01'), '2026-01')
        self.assertEqual(to_month('2026-01-15'), '2026-01')
        self.assertEqual(to_month(date(2026, 1, 15)), '2026-01')
        self.assertEqual(to_month((2026, 1)), '2026-01')

        with self.assertRaises(BillingError):
            to_month('not a month')

        with self.assertRaises(BillingError):
            to_month('2026-13')

    def test_to_decimal(self):
        self.assertEqual(to_decimal(1), Decimal('1'))
        self.assertEqual(to_decimal(0.1), Decimal('0.1'))
        self.assertEqual(to_decimal('1.10'), Decimal('1.10'))

        for bad in (True, None, '', 'abc', float('nan'), float('inf')):
            with self.assertRaises(BillingError):
                to_decimal(bad)


class TestIncrementalEqualsFullRecomputation(AgateTestCase):
    """
    Correcting a ledger must give exactly the same bills as rebuilding it
    from the corrected records.
    """

    def test_random_corrections_match_rebuild(self):
        import random

        rng = random.Random(20260101)

        for _ in range(5):
            ledger = make_ledger()
            records = {}

            for i in range(30):
                usage_id = 'u%02i' % i
                record = {
                    'usage_id': usage_id,
                    'customer': rng.choice(['a', 'b']),
                    'plan': 'gold',
                    'date': '2026-%02i-%02i' % (rng.choice([1, 2]), rng.randint(1, 28)),
                    'quantity': rng.randint(0, 120),
                }
                ledger.add_usage(record)
                records[usage_id] = record

            for _ in range(15):
                usage_id = rng.choice(list(records))
                operation = rng.choice(['quantity', 'date', 'customer', 'delete'])

                if operation == 'quantity':
                    value = rng.randint(0, 200)
                    ledger.update_usage(usage_id, quantity=value)
                    records[usage_id]['quantity'] = value
                elif operation == 'date':
                    value = '2026-%02i-%02i' % (rng.choice([1, 2]), rng.randint(1, 28))
                    ledger.update_usage(usage_id, date=value)
                    records[usage_id]['date'] = value
                elif operation == 'customer':
                    value = rng.choice(['a', 'b', 'c'])
                    ledger.update_usage(usage_id, customer=value)
                    records[usage_id]['customer'] = value
                else:
                    ledger.delete_usage(usage_id)
                    del records[usage_id]

                rebuilt = make_ledger()

                for record in records.values():
                    rebuilt.add_usage(record)

                self.assertEqual(
                    {key: bill['total'] for key, bill in ledger.bills().items()},
                    {key: bill['total'] for key, bill in rebuilt.bills().items()},
                )
                self.assertEqual(
                    {key: values for key, values in ledger.allocations().items()},
                    {key: values for key, values in rebuilt.allocations().items()},
                )
