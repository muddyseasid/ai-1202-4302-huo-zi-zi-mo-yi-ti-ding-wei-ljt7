from .contracts import Allocation, Claim, TicketOptions


def coordinate(outcomes, fixed_claims=()):
    """把每单的通过裁决压缩成抽屉级候选。

    同一张单里多条记录落在同一抽屉时只算一个候选；抽屉来自字模记录的
    ``fields.drawer``，批前预约与停用已在裁决阶段剔除，不会出现在这里。
    """
    tickets = []
    for position, outcome in enumerate(outcomes):
        policy = outcome['policy']
        frame = outcome['frame']
        window = policy.review['press']
        opens = frame.facts['opens']
        closes = frame.facts['closes']
        drawers = tuple(sorted({
            entry.details['drawer']
            for entry in policy.allowed
            if entry.eligible and 'drawer' in entry.details
        }))
        tickets.append(TicketOptions(
            request=frame.request, opens=opens, closes=closes, order=position,
            drawers=drawers, decisions=tuple(policy.allowed),
        ))
    claims = tuple(Claim(item['drawer'], item['opens'], item['closes'], item['owner'])
                   for item in fixed_claims)
    return tickets, claims


def _decision_drawer(decision):
    return decision.details.get('drawer')


def allocate(tickets, fixed_claims):
    """全局分配稀缺抽屉。

    排序键先按候选抽屉数（紧单优先，宽松单让孤模），再按批内提交顺序，
    最后按 request 字典序兜底，保证同版重放结果完全一致、排位稳定。
    占用判定只在借用时段重叠时生效，时段不重叠的单可复用同一抽屉。
    幂等重放的旧回执（fixed_claims）视为既成占用，先进入占用表。
    """
    occupied = list(fixed_claims)
    granted, lost = {}, {}
    ranking = sorted(tickets, key=lambda ticket: (ticket.scarcity, ticket.order, ticket.request))
    order = tuple(ticket.request for ticket in sorted(tickets, key=lambda ticket: ticket.order))
    for ticket in ranking:
        ticket_granted, ticket_lost = [], []
        for drawer in ticket.drawers:
            candidate = Claim(drawer, ticket.opens, ticket.closes, ticket.request)
            blocker = next((claim for claim in occupied if claim.overlaps(candidate)), None)
            if blocker is None:
                occupied.append(candidate)
                ticket_granted.append(drawer)
            else:
                ticket_lost.append(drawer)
        granted[ticket.request] = tuple(sorted(ticket_granted))
        lost[ticket.request] = tuple(sorted(ticket_lost))
    return Allocation(granted=granted, lost=lost, fixed_claims=tuple(fixed_claims), order=order)


def losing_decisions(allocation, outcomes):
    """返回每个 request 下因批内争抢落选的裁决，供响应层改判为 withheld。"""
    losers = {}
    lost_map = allocation.lost
    for outcome in outcomes:
        request = outcome['frame'].request
        blocked_drawers = set(lost_map.get(request, ()))
        if not blocked_drawers:
            losers[request] = ()
            continue
        losers[request] = tuple(
            decision for decision in outcome['policy'].allowed
            if _decision_drawer(decision) in blocked_drawers
        )
    return losers
