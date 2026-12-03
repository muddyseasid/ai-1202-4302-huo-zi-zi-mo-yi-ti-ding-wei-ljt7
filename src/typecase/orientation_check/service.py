from dataclasses import dataclass, replace
from math import isfinite

from .contracts import Decision, GlyphVariants, refuse
from .check_rules import evaluate, engraved_head, verify_need, drawer_disposition
from ..batch_dispatch.contracts import CONTENDED
from ..primitives import Problem


@dataclass(frozen=True)
class ServiceResult:
    edition: int
    signal_head: int
    allowed: tuple[Decision, ...]
    withheld: tuple[Decision, ...]
    review: dict


def decide(retrieval, live, frame, intent):
    if retrieval.edition != live.edition or intent.stamp != retrieval.stamp:
        raise Problem('POLICY_VERSION_CHANGED', status=409)
    requirements = GlyphVariants.read(intent.facts)
    verify_need(requirements)
    evaluated = evaluate(retrieval.hits, requirements, frame, live.states, intent)
    evaluated = tuple(evaluated)
    expected = {hit.row['key'] for hit in retrieval.hits}
    seen = {entry.hit.row['key'] for entry in evaluated}
    if seen != expected or len(evaluated) != len(seen):
        raise RuntimeError('business decisions must account for each candidate exactly once')
    for entry in evaluated:
        if entry.hit.edition != retrieval.edition or not isfinite(entry.value):
            raise RuntimeError('decision issued with inconsistent search evidence')
    allowed = tuple(replace(entry,details={**entry.details,**engraved_head(entry.hit,requirements,frame)})
                    for entry in evaluated if entry.eligible)
    withheld = tuple(entry for entry in evaluated if not entry.eligible)
    return ServiceResult(retrieval.edition, live.sequence, allowed, withheld, drawer_disposition(requirements,allowed,withheld))


def recontend(result, losing):
    """整批协调后，把争抢落选的候选改判为批内占用，保持每候选恰好一次处置。"""
    losing_keys = {entry.hit.row['key'] for entry in losing}
    if not losing_keys:
        return result
    current = {entry.hit.row['key']: entry for entry in result.allowed}
    unknown = losing_keys - current.keys()
    if unknown:
        raise RuntimeError('batch contention can only reclassify accepted candidates')
    demoted = []
    for entry in losing:
        demoted.append(Decision(entry.hit, False, CONTENDED, 0.0, dict(entry.details)))
    allowed = tuple(entry for entry in result.allowed if entry.hit.row['key'] not in losing_keys)
    withheld = (*result.withheld, *demoted)
    review = {group: dict(section) for group, section in result.review.items()}
    press = dict(review['press'])
    dispositions = dict(press['dispositions'])
    dispositions[CONTENDED] = len(demoted)
    press['dispositions'] = dispositions
    review['press'] = press
    return ServiceResult(result.edition, result.signal_head, allowed, withheld, review)
