from dataclasses import replace

from captionspot.sightline_forecast.contracts import Cohort
from captionspot.session_order.service import choose_with_metrics
from captionspot.session_order.contracts import (
    DisplayPolicy, diversified_order, primary_quota, canonical_order,
)
from captionspot.model import Candidate, Request, record
from tests.fixture import Base, REGISTRY, SAMPLE


def hit(key, group, score, revision=1):
    row = record(SAMPLE | {'key': key, 'group': group, 'revision': revision})
    return Candidate(key, row, 1.0, signal=score)


class TestPrimaryQuota(Base):
    def test_full_share_reserves_every_seat_for_main_hall(self):
        self.assertEqual(primary_quota(5, 1.0), 5)

    def test_partial_share_keeps_at_least_one_main_seat(self):
        self.assertEqual(primary_quota(4, .75), 3)
        self.assertEqual(primary_quota(3, .6), 2)


class TestDiversifiedOrder(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse({'query': 'x', 'at': 12000, 'limit': 3})
        self.policy = DisplayPolicy.load(
            self.snapshot.policy | {'selection': {'halls': {
                'promote_groups': True, 'primary_share': 1.0, 'max_score_loss': .15}}})

    def order(self, pool):
        return diversified_order(pool, self.request.limit, self.policy)

    def test_main_hall_that_fills_quota_keeps_canonical_score_order(self):
        pool = [hit('m1', 'main', .9), hit('m2', 'main', .89), hit('m3', 'main', .88),
                hit('s1', 'side', .87)]
        ordered, promotions = self.order(pool)
        self.assertEqual([h.key for h in ordered], ['m1', 'm2', 'm3', 's1'])
        self.assertEqual(promotions, [])

    def test_main_hall_is_seated_first_when_it_cannot_fill_quota(self):
        pool = [hit('m1', 'main', .9), hit('s1', 'side', .85), hit('s2', 'side', .8)]
        ordered, promotions = self.order(pool)
        self.assertEqual([h.key for h in ordered], ['m1', 's1', 's2'])
        self.assertEqual([item['key'] for item in promotions], ['s1', 's2'])
        self.assertTrue(all(item['gap'] >= 0 for item in promotions))

    def test_quality_gap_above_bound_leaves_slot_empty_instead_of_padding(self):
        pool = [hit('m1', 'main', .9), hit('s_ok', 'side', .86), hit('s_weak', 'side', .6)]
        ordered, promotions = self.order(pool)
        self.assertEqual([h.key for h in ordered], ['m1', 's_ok'])
        self.assertEqual([item['key'] for item in promotions], ['s_ok'])
        self.assertNotIn('s_weak', [h.key for h in ordered])

    def test_tighter_bound_rejects_every_secondary_hall(self):
        strict = replace(self.policy, max_score_loss=.03)
        pool = [hit('m1', 'main', .9), hit('s_ok', 'side', .86), hit('s_weak', 'side', .6)]
        ordered, promotions = diversified_order(pool, self.request.limit, strict)
        self.assertEqual([h.key for h in ordered], ['m1'])
        self.assertEqual(promotions, [])

    def test_strong_secondary_hall_is_not_demoted_below_weak_main(self):
        # A side hall outscoring the main bar has a negative gap and is admitted.
        pool = [hit('m1', 'main', .7), hit('s1', 'side', .95), hit('s2', 'side', .9)]
        ordered, promotions = self.order(pool)
        self.assertEqual([h.key for h in ordered], ['m1', 's1', 's2'])
        self.assertTrue(all(item['gap'] < 0 for item in promotions))

    def test_disabled_feature_returns_pure_score_order(self):
        off = replace(self.policy, promote_groups=False)
        pool = [hit('m1', 'main', .7), hit('s1', 'side', .95), hit('s2', 'side', .9)]
        ordered, promotions = diversified_order(pool, self.request.limit, off)
        self.assertEqual([h.key for h in ordered], [h.key for h in canonical_order(pool)])
        self.assertEqual(promotions, [])

    def test_ordering_is_stable_across_input_permutation(self):
        pool = [hit('m1', 'main', .9), hit('s1', 'side', .85), hit('s2', 'side', .8)]
        first, _ = self.order(pool)
        second, _ = self.order(list(reversed(pool)))
        self.assertEqual([h.key for h in first], [h.key for h in second])


class TestDiversifiedSelection(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse({'query': 'x', 'at': 12000, 'limit': 3})

    def select(self, pool, *, bound=.15, enabled=True):
        state = replace(self.snapshot, policy=self.snapshot.policy | {'selection': {'halls': {
            'promote_groups': enabled, 'max_score_loss': bound}}})
        return choose_with_metrics(state, self.request, Cohort(), pool)

    def test_response_exposes_promotion_audit_and_short_panel(self):
        pool = [hit('m1', 'main', .9), hit('s_ok', 'side', .86), hit('s_weak', 'side', .6)]
        out = self.select(pool)
        self.assertEqual([item['key'] for item in out['items']], ['m1', 's_ok'])
        self.assertEqual(out['group_promotions'][0]['key'], 's_ok')
        self.assertEqual(out['available'], 2)
        self.assertEqual(out['selection_metrics']['shown'], 2)
        self.assertEqual(out['selection_metrics']['eligible'], 3)

    def test_feature_off_response_has_no_promotions(self):
        pool = [hit('m1', 'main', .7), hit('s1', 'side', .95)]
        out = self.select(pool, enabled=False)
        self.assertEqual(out['group_promotions'], [])
        self.assertEqual([item['key'] for item in out['items']], ['s1', 'm1'])

    def test_fixed_pool_is_reproducible_across_calls(self):
        pool = [hit('m1', 'main', .9), hit('s1', 'side', .85), hit('s2', 'side', .8)]
        first = self.select(pool)
        second = self.select(list(reversed(pool)))
        self.assertEqual(
            [(i['key'], i['score'], i['ordinal']) for i in first['items']],
            [(i['key'], i['score'], i['ordinal']) for i in second['items']],
        )
        self.assertEqual(first['group_promotions'], second['group_promotions'])

    def test_rejected_hall_does_not_reappear_on_a_later_page(self):
        state = replace(self.snapshot, policy=self.snapshot.policy | {'selection': {'halls': {
            'promote_groups': True, 'max_score_loss': .15}}})
        pool = [hit('m1', 'main', .9), hit('m2', 'main', .88),
                hit('s1', 'side', .86), hit('s_weak', 'side', .5)]
        first_page = replace(self.request, limit=2)
        page_one = choose_with_metrics(state, first_page, Cohort(), pool)
        self.assertEqual(page_one['omitted_after_cap'], 1)
        page_two = choose_with_metrics(
            state, replace(first_page, cursor=page_one['next_cursor']), Cohort(), pool)
        reachable = {item['key'] for item in page_one['items'] + page_two['items']}
        self.assertNotIn('s_weak', reachable)
        self.assertTrue(page_two['end_reached'])
