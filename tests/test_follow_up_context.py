from dataclasses import replace

from captionspot.show_aliases.service import compile_index, retrieve
from captionspot.show_aliases.rewrite import context_match, query, shingles
from captionspot.model import Request
from tests.fixture import Base, REGISTRY


class TestFollowUpContext(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.view = self.desk.catalog.read()

    def test_follow_up_alias_is_expanded_before_matching(self):
        # The catalog alias maps 故城信 -> 旧城来信; a follow-up carrying the alias
        # must be expanded so the canonical show name matches the entries.
        request = Request.parse({'query': '故城信', 'follow_up': '要故城信的周末场', 'at': 12000})
        hits = retrieve(self.view, request)
        self.assertTrue(hits)
        for hit in hits:
            note = next(item for item in hit.evidence if item['type'] == 'follow_up')
            self.assertIn('旧城来信', note['expanded'])
            self.assertIn('旧城来信', note['matched_aliases'])

    def test_follow_up_feature_lifts_matching_near_phrase_candidate(self):
        rows = {
            'a': {'key': 'a', 'title': '甲乙工坊', 'revision': 1, 'group': 'main', 'tags': []},
            'b': {'key': 'b', 'title': '乙丙戏台', 'revision': 1, 'group': 'side', 'tags': []},
        }
        index = {'table': {
            'a': {'terms': ['甲乙工坊'], 'shingles': sorted(shingles('甲乙工坊'))},
            'b': {'terms': ['乙丙戏台'], 'shingles': sorted(shingles('乙丙戏台'))},
        }, 'aliases': {}, 'cap': 24, 'boost': .18}
        baseline = query(index, rows, Request.parse({'query': '甲乙丙', 'at': 1}))
        lifted = query(index, rows, Request.parse({'query': '甲乙丙', 'follow_up': '戏台', 'at': 1}))
        before = {hit.key: hit.relevance for hit in baseline}
        after = {hit.key: hit.relevance for hit in lifted}
        self.assertEqual(before['a'], after['a'])
        self.assertGreater(after['b'], before['b'])
        self.assertEqual(next(h for h in lifted if h.key == 'b').source, 'near_follow_up')

    def test_phrase_match_is_capped_but_carries_context_evidence(self):
        request = Request.parse({'query': '故城信', 'follow_up': '周末', 'at': 12000})
        hits = retrieve(self.view, request)
        first = next(hit for hit in hits if hit.key == 'first')
        self.assertEqual(first.relevance, 1.0)
        note = next(item for item in first.evidence if item['type'] == 'follow_up')
        self.assertGreater(note['affinity'], 0)
        self.assertTrue(any('周末' in feature for feature in note['matched_features']))

    def test_empty_follow_up_is_neutral_and_reproducible(self):
        plain = Request.parse({'query': '故城信', 'at': 12000})
        blank = Request.parse({'query': '故城信', 'follow_up': '   ', 'at': 12000})
        self.assertEqual(
            [(h.key, round(h.relevance, 9)) for h in retrieve(self.view, plain)],
            [(h.key, round(h.relevance, 9)) for h in retrieve(self.view, blank)],
        )
        hit = retrieve(self.view, blank)[0]
        self.assertFalse(any(item['type'] == 'follow_up' for item in hit.evidence))

    def test_fixed_inputs_produce_identical_scores(self):
        request = Request.parse({'query': '故城信', 'follow_up': '周末', 'at': 12000})
        rows = dict(self.view.rows)
        signature = lambda view: {h.key: (h.source, round(h.relevance, 9))
                                  for h in retrieve(view, request)}
        first = signature(replace(self.view, rows=rows))
        shuffled = dict(reversed(list(rows.items())))
        rebuilt = compile_index(shuffled, self.view.policy, {}, set(shuffled))
        second = signature(replace(self.view, rows=shuffled, index=rebuilt))
        self.assertEqual(first, second)

    def test_context_affinity_is_bounded_to_unit_interval(self):
        entry = self.view.index['table']['first']
        affinity, note = context_match('周末 周末 周末', self.view.index['aliases'], entry, 24)
        self.assertLessEqual(affinity, 1.0)
        self.assertGreaterEqual(affinity, 0.0)
        self.assertEqual(note['type'], 'follow_up')
