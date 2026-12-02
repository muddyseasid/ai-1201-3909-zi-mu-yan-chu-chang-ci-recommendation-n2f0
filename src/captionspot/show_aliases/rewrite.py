from dataclasses import dataclass
from difflib import SequenceMatcher
import unicodedata

from ..model import Candidate
from .contracts import normalized


@dataclass(frozen=True)
class Mark:
    start: int
    end: int
    canon: str


def with_offsets(text):
    pieces = []
    owner = []
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and (unicodedata.combining(text[end]) or text[end] in '\ufe0e\ufe0f'):
            end += 1
        part = unicodedata.normalize('NFKC', text[start:end]).casefold()
        pieces.append(part)
        owner.extend([(start, end)] * len(part))
        start = end
    return ''.join(pieces), owner


def rewrite(phrase, alias_map):
    canonical, source = with_offsets(phrase)
    order = sorted(alias_map, key=lambda alias: (-len(alias), alias))
    tokens, spans = [], []
    offset = 0
    while offset < len(canonical):
        matched = next((alias for alias in order if canonical.startswith(alias, offset)), '')
        if not matched:
            tokens.append(canonical[offset])
            offset += 1
            continue
        end = offset + len(matched)
        start_raw, end_raw = source[offset][0], source[end - 1][1]
        tokens.append(alias_map[matched])
        spans.append(Mark(start_raw, end_raw, alias_map[matched]))
        offset = end
        while offset < len(source) and source[offset][0] < end_raw:
            offset += 1
    return ''.join(tokens).strip(), spans


def shingles(term):
    run = ''.join(letter for letter in term if letter.isalnum())
    return {run[i:i+2] for i in range(len(run)-1)} or ({run} if run else set())


def build(rows, policy, previous, changed):
    table = {}
    for key, row in rows.items():
        terms = [normalized(row['title']), *(normalized(tag) for tag in row['tags'])]
        signatures = set().union(*(shingles(term) for term in terms))
        table[key] = {'terms': terms, 'shingles': sorted(signatures)}
    return {'table': table, 'aliases': policy.aliases, 'cap': policy.term_cap,
            'boost': policy.context_boost}


def contextual_overlap(phrase, prior, limit):
    fragments = sorted(shingles(phrase))
    if not fragments:
        return 0
    return len(set(fragments[:limit]).intersection(prior)) / min(limit, len(fragments))


def context_match(follow_up, alias_map, entry, cap):
    """Expand a follow-up question through the alias dictionary and score its features.

    Returns the bounded affinity in [0, 1] plus an auditable evidence row. An empty
    follow-up or one without any usable fragment is a neutral, reproducible zero.
    """
    expanded, marks = rewrite(follow_up, alias_map)
    grams = shingles(expanded)
    if not grams:
        return 0.0, {'type': 'follow_up', 'raw': follow_up, 'expanded': expanded,
                     'matched_aliases': [], 'matched_features': [], 'affinity': 0.0}
    matched_aliases = sorted({span.canon for span in marks})
    matched_features = sorted({term for term in entry['terms']
                               if any(token and token in term for token in grams)})
    # Fraction of the follow-up's bigrams the entry explains; bounded to a unit weight.
    overlap = min(1.0, len(grams.intersection(entry['shingles'])) / min(len(grams), cap))
    direct = 1.0 if any(expanded in term for term in entry['terms']) else 0.0
    # Direct feature containment (e.g. 周末 / 侧厅) outweighs loose bigram overlap.
    affinity = min(1.0, max(direct, overlap))
    evidence = {'type': 'follow_up', 'raw': follow_up, 'expanded': expanded,
                'matched_aliases': matched_aliases, 'matched_features': matched_features,
                'follow_bigrams': len(grams), 'affinity': round(affinity, 7)}
    return affinity, evidence


def lexical_proof(raw, folded, entry):
    token_order = sorted(shingles(folded))
    declared = frozenset(entry['shingles'])
    represented = [token for token in token_order if token in declared]
    # A whole-string match is stronger than isolated bigrams spread over several labels.
    lengths = [len(term) for term in entry['terms'] if folded in term]
    containing = min(lengths) if lengths else None
    return {'type':'phrase_match','matched_bigrams':len(represented),'search_bigrams':len(token_order),
            'whole_phrase': containing is not None, 'shortest_label':containing, 'characters':len(raw)}


def query(index, rows, request):
    lookup, marks = rewrite(request.query, index['aliases'])
    grams = shingles(lookup)
    effective = index['cap']
    if not grams:
        return []
    boost = index.get('boost', .18)
    output = []
    for key, entry in index['table'].items():
        if key not in rows:
            continue
        overlap = len(grams.intersection(entry['shingles'])) / len(grams)
        if overlap < .5:
            continue
        explanation = lexical_proof(request.query, lookup, entry)
        exact = explanation['whole_phrase']
        evidence = tuple({'type': 'rewrite', 'start': span.start, 'end': span.end,
                          'source': request.query[span.start:span.end], 'canonical': span.canon}
                         for span in marks)
        if exact:
            confidence, method = 1.0, 'phrase'
        else:
            closeness = max(SequenceMatcher(None, lookup, term, autojunk=False).ratio()
                            for term in entry['terms'])
            confirmation = contextual_overlap(request.follow_up, entry['shingles'], effective)
            confidence, method = min(.98, .61 * overlap + .35 * closeness + .04*confirmation), 'near_phrase'
        # A follow-up question expands aliases and features, then lifts the entries that
        # match them. The lift is bounded so it can never exceed a full phrase match.
        context = ()
        if request.follow_up:
            affinity, context_note = context_match(request.follow_up, index['aliases'], entry, effective)
            context = (context_note,)
            if affinity > 0:
                confidence = min(1.0, confidence + boost * affinity)
                method = 'follow_up' if method == 'phrase' else 'near_follow_up'
        result = Candidate(key, rows[key], confidence, (*evidence, explanation, *context), source=method)
        output.append(result)
    return output
