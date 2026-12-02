import dataclasses
from dataclasses import dataclass, field
from typing import Mapping

from ..model import ContractError, identifier, integer, mapping, number


@dataclass(frozen=True)
class DisplayPolicy:
    floor: float
    request_cap: int
    settings: Mapping = field(default_factory=dict)
    primary_group: str = 'main'
    primary_share: float = 1.0
    max_score_loss: float = 0.15
    promote_groups: bool = False

    @classmethod
    def load(cls, policy):
        params = mapping(policy.get('selection', {}), 'selection')
        plan = cls(number(params.get('floor', .08), 'score floor', 0, 20),
                   integer(params.get('request_cap', 15), 'request_cap', 1, 30), params)
        halls = mapping(params.get('halls', {}), 'selection.halls')
        return dataclasses.replace(
            plan,
            primary_group=identifier(halls.get('primary_group', 'main'), 'primary_group'),
            primary_share=number(halls.get('primary_share', 1.0), 'primary_share', .5, 1),
            max_score_loss=number(halls.get('max_score_loss', .15), 'max_score_loss', 0, 1),
            promote_groups=bool(halls.get('promote_groups', False)),
        )


def render(candidate):
    return {'key': candidate.key, 'title': candidate.row['title'], 'score': round(candidate.score, 7),
            'revision': candidate.row['revision'], 'group': candidate.row['group'],
            'source': candidate.source, 'evidence': [item for item in candidate.evidence if item['type'] != 'passage']}


def surviving(pool, policy):
    return [hit for hit in pool if hit.score > 0 and hit.score >= policy.floor]


def canonical_order(pool):
    return sorted(pool, key=lambda hit: (-hit.score, -hit.row['revision'], hit.key))


def primary_quota(limit, share):
    """Minimum main-hall seats the panel tries to fill before promoting side halls."""
    if share >= 1:
        return limit
    return max(1, round(limit * share))


def diversified_order(pool, limit, policy):
    """Main-hall-first panel with bounded backfill from secondary halls.

    The canonical score order always remains the underlying truth. Diversification
    only changes the panel when the main hall cannot fill its own quota:

    * the available main-hall entries are seated first in score order, anchoring the
      primary intent and protecting the main quota from being displaced;
    * remaining seats are backfilled from secondary halls in score order, but a side
      hall is admitted only while its score stays within ``max_score_loss`` of the
      weakest seated main-hall entry. The first side that misses the bar stops the
      backfill (later sides score no higher), so a weak hall is never force-fit just to
      pad the count and the ranking is not distorted;
    * when the main hall can fill the quota, the pure score order is returned unchanged.

    The returned audit lists every backfilled secondary hall with its score gap against
    the main-hall quality bar, including negative gaps for halls that outscore the bar.
    """
    ranked = canonical_order(pool)
    if not policy.promote_groups or len(ranked) <= 1 or limit <= 1:
        return ranked, []
    groups = {hit.row['group'] for hit in ranked}
    if len(groups) < 2 or policy.primary_group not in groups:
        return ranked, []
    quota = primary_quota(limit, policy.primary_share)
    main = [hit for hit in ranked if hit.row['group'] == policy.primary_group]
    if len(main) >= quota:
        return ranked, []
    secondary = [hit for hit in ranked if hit.row['group'] != policy.primary_group]
    panel = list(main)
    quality_bar = main[-1].score
    promotions = []
    admitted = {hit.key for hit in panel}
    for side in secondary:
        if len(panel) >= limit:
            break
        gap = quality_bar - side.score
        if gap > policy.max_score_loss:
            # Quality gap exceeded: stop backfilling rather than pad with a weak hall.
            break
        promotions.append({'key': side.key, 'group': side.row['group'],
                           'gap': round(gap, 7), 'rank_basis': 'bounded_backfill'})
        panel.append(side)
        admitted.add(side.key)
    # Rejected side halls (and any lower-scored sides after them) are dropped from the
    # diversified ordering so they cannot reach later pages and quietly pad the panel.
    return panel, promotions


def demand_limit(request, policy):
    return min(request.limit, policy.request_cap)


def selection_metrics(pool, items):
    by_key = {item.key: item for item in pool}
    shown = [by_key[item['key']] for item in items]
    count = len(shown)
    groups_available = {hit.row['group'] for hit in pool}
    groups_shown = {hit.row['group'] for hit in shown}
    from math import fsum
    total_score = fsum(item.score for item in shown)
    return {'shown': count, 'eligible': len(pool), 'groups_shown': len(groups_shown),
            'groups_eligible': len(groups_available), 'mean_score': round(total_score/count, 7) if count else None}
