from .matrix_register import service as intake
from .face_impressions import service as versions
from .glyph_variants import service as language
from .drawer_locator import service as finder
from .orientation_check import service as review
from .loan_desk_events import service as signals
from .loan_ticket import service as results
from .batch_dispatch import service as dispatch
from .domain import MARKET, FIELD_RULES
from .primitives import Principal, Problem, RequestFrame, integer, key, moment, record, vector
from .store import Store


class Desk:
    def __init__(self, db):
        self.store = Store(db)

    def stage(self, feed):
        with self.store.transaction(write=True) as transaction:
            receipt = intake.register(transaction,feed,FIELD_RULES,MARKET)
        return receipt

    def publish_source(self, tx, feed):
        reference = feed.get('batch')
        if reference is not None:
            validated = key(reference,'batch')
            return validated,intake.get(tx,validated)['rows']
        if 'aliases' in feed:
            return 'dictionary',[]
        raise Problem('RELEASE_HAS_NO_SOURCE')

    def release(self, feed):
        submitted = moment(feed.get('at'))
        with self.store.transaction(write=True) as transaction:
            origin, edits = self.publish_source(transaction,feed)
            return versions.release(transaction,feed.get('expected'),edits,feed.get('aliases'),origin,submitted)

    def restore(self, recovery):
        with self.store.transaction(write=True) as journal:
            return versions.restore(journal,recovery.get('expected'),recovery.get('target'),moment(recovery.get('at')))

    def update(self, details):
        with self.store.transaction(write=True) as ledger:
            current = versions.head(ledger)
            return signals.write(ledger,details,current)

    def lookup(self, body, caller):
        # 单条入口保持严格语义：请求键冲突等错误直接抛出，不进入错单隔离。
        decision = self.lookup_many({'queries':[body]},caller,strict=True)['decisions'][0]
        if 'error' in decision:
            raise Problem(decision['error'], decision.get('field'), decision.get('status',400))
        return decision

    def lookup_many(self, body, caller, *, strict=False):
        data = vector(body.get('queries'),'queries',24)
        role_key = ':'.join((caller.market,caller.role,caller.name))
        batch_mode = len(data) > 1 and not strict
        if batch_mode:
            seen_requests, duplicates = set(), set()
            for entry in data:
                message = record(entry,'query')
                request_id = message.get('request')
                if isinstance(request_id,str) and request_id in seen_requests:
                    duplicates.add(request_id)
                if isinstance(request_id,str):
                    seen_requests.add(request_id)
        with self.store.transaction(write=True) as journal:
            edition = versions.head(journal)
            scenarios, failures = [], {}
            for position,entry in enumerate(data):
                try:
                    message = record(entry,'query')
                    if batch_mode and isinstance(message.get('request'),str) and message['request'] in duplicates:
                        raise Problem('DUPLICATE_REQUEST_IN_BATCH','request',409)
                    scenario = RequestFrame.read(message,caller)
                    if scenario.follows is not None and caller.name == 'anonymous':
                        raise Problem('CONVERSATION_REQUIRES_IDENTITY',status=401)
                except Problem as problem:
                    if strict:
                        raise
                    failures[position] = problem
                    scenarios.append(None)
                    continue
                scenarios.append(scenario)

            # 每张单独立完成查询理解、检索与业务裁决；幂等命中也重跑管线，
            # 使授权收紧、停用等实时事件按当前时间重新核验，仅在落库时去重。
            outcomes = []
            for position,(entry,scenario) in enumerate(zip(data,scenarios,strict=True)):
                if scenario is None:
                    continue
                message = record(entry,'query')
                try:
                    original, mark = results.guard(journal,role_key,scenario.request,message)
                    thread = results.previous(journal,role_key,scenario.follows)
                    requested = language.prepare(scenario,edition,thread)
                    market = signals.snapshot(journal,edition,scenario.at)
                    listing = finder.retrieve(requested,edition,scenario,market)
                    vetted = review.decide(listing,market,scenario,requested)
                except Problem as problem:
                    if strict:
                        raise
                    failures[position] = problem
                    continue
                outcomes.append({'position':position,'frame':scenario,'message':message,'mark':mark,
                                 'original':original,'terms':requested,'retrieval':listing,'policy':vetted})

            # 幂等重放是同一借用单的重发，不构成其他单的既占；固定占用只来自
            # 批前预约/停用等已在裁决阶段扣减的状态，这里以当前候选重新协调。
            if batch_mode:
                allocation = self._allocate(outcomes, [])
                losers = dispatch.losing_decisions(allocation, outcomes)
            else:
                allocation, losers = None, {}

            response = []
            for position,scenario in enumerate(scenarios):
                if position in failures:
                    problem = failures[position]
                    response.append({'error':problem.code,'field':problem.field,
                                     'status':problem.status,'position':position})
                    continue
                item = next(work for work in outcomes if work['position'] == position)
                lost = losers.get(item['frame'].request, ())
                policy = review.recontend(item['policy'], lost) if lost else item['policy']
                manifest = allocation.manifest_for(item['frame'].request) if batch_mode else None
                response.append(results.issue(journal,item['original'],role_key,item['mark'],item['frame'],
                                              item['terms'],item['retrieval'],policy,manifest))
            return {'edition':edition.number,'decisions':response}

    @staticmethod
    def _allocate(outcomes, fixed_claims):
        if not outcomes:
            return dispatch.Allocation()
        tickets, fixed = dispatch.coordinate(outcomes, fixed_claims)
        return dispatch.allocate(tickets, fixed)

    def bootstrap(self, plan):
        with self.store.transaction(write=True) as con:
            latest = versions.head(con)
            if latest.number:
                raise Problem('BOOTSTRAP_REQUIRES_EMPTY_DESK',status=409)
            accepted = intake.register(con,plan['feed'],FIELD_RULES,MARKET)
            edition = versions.release(con,0,intake.get(con,accepted['batch'])['rows'],plan['aliases'],accepted['batch'],plan['at'])
            current = versions.head(con)
            applied = [signals.write(con,event,current) for event in plan['before']]
            return {'import':accepted,'release':edition,'signals':applied}

    def inspect(self):
        with self.store.transaction() as journal:
            state = versions.head(journal)
            package = {'edition':state.number,'stamp':state.stamp,'history':versions.history(journal,40)}
            return package | {'current_records':len(state.rows),'dictionary_entries':len(state.aliases),
                              'remembered_withdrawals':len(state.tombstones),'traffic':results.reconcile(journal)}

    def health(self):
        return self.store.healthy()


def principal(role, identity=None):
    return Principal(identity or 'local-console',role,MARKET)
