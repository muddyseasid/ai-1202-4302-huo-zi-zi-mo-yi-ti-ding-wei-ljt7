from typecase.batch_dispatch.contracts import Claim, TicketOptions
from typecase.batch_dispatch.service import allocate, coordinate, losing_decisions
from typecase.orientation_check.contracts import Decision
from typecase.primitives import stable
from tests import Workspace


def _row(key, drawer, face, orientation, tags, label):
    return {
        'audience': ['reader', 'reviewer'],
        'body': f'宋体宝字异体，字面为{("镜刻" if orientation == "mirrored" else "正刻")}，{label}。',
        'closes': 1796205600,
        'fields': {'drawer': drawer, 'edition_year': 1952, 'face': face,
                   'height_mm': 23.32, 'orientation': orientation, 'series': 'song'},
        'group': 'north', 'key': key, 'label': label, 'market': 'letterpress',
        'opens': 1796173200, 'revision': 1, 'tags': tags,
    }


class TestAllocationRules(Workspace):
    def test_claim_overlap_uses_half_open_windows(self):
        first = Claim('N-08', 100, 200, 'a')
        self.assertTrue(first.overlaps(Claim('N-08', 150, 250, 'b')))
        # 端点相接（左闭右开）不算争抢，不同抽屉也不算。
        self.assertFalse(first.overlaps(Claim('N-08', 200, 300, 'b')))
        self.assertFalse(first.overlaps(Claim('N-09', 150, 250, 'b')))

    def test_scarce_ticket_outranks_earlier_loose_ticket(self):
        # 宽松单先提交且候选更宽，孤模仍须让给只有一个候选抽屉的紧单。
        loose = TicketOptions('loose', 100, 200, 0, ('N-08', 'N-09'))
        tight = TicketOptions('tight', 100, 200, 1, ('N-08',))
        plan = allocate((loose, tight), ())
        self.assertEqual(plan.granted, {'loose': ('N-09',), 'tight': ('N-08',)})
        self.assertEqual(plan.lost, {'loose': ('N-08',), 'tight': ()})
        self.assertEqual(plan.order, ('loose', 'tight'))

    def test_disjoint_windows_reuse_the_same_drawer(self):
        early = TicketOptions('early', 100, 200, 0, ('N-08',))
        late = TicketOptions('late', 200, 300, 1, ('N-08',))
        plan = allocate((early, late), ())
        self.assertEqual(plan.granted, {'early': ('N-08',), 'late': ('N-08',)})
        self.assertEqual(plan.lost, {'early': (), 'late': ()})

    def test_allocation_is_deterministic_under_input_permutation(self):
        loose = TicketOptions('loose', 100, 200, 0, ('N-08', 'N-09'))
        tight = TicketOptions('tight', 100, 200, 1, ('N-08',))
        first = allocate((loose, tight), ())
        second = allocate((tight, loose), ())
        self.assertEqual(stable(first.granted), stable(second.granted))
        self.assertEqual(stable(first.lost), stable(second.lost))

    def test_fixed_claims_are_seated_before_batch_tickets(self):
        fixed = (Claim('N-08', 100, 200, 'prior-loan'),)
        tight = TicketOptions('tight', 100, 200, 0, ('N-08',))
        plan = allocate((tight,), fixed)
        self.assertEqual(plan.granted, {'tight': ()})
        self.assertEqual(plan.lost, {'tight': ('N-08',)})

    def test_losing_decisions_only_covers_accepted_candidates(self):
        accepted = (
            Decision(object(), True, 'DRAWER_MATCH', details={'drawer': 'N-08'}),
            Decision(object(), True, 'DRAWER_MATCH', details={'drawer': 'N-09'}),
        )
        ticket = TicketOptions('tight', 100, 200, 0, ('N-08', 'N-09'), decisions=accepted)

        class _Policy:
            allowed = accepted

        class _Frame:
            request = 'tight'

        outcomes = [{'frame': _Frame(), 'policy': _Policy()}]
        plan = allocate((ticket,), ())
        plan.lost['tight'] = ('N-08',)
        losers = losing_decisions(plan, outcomes)
        self.assertEqual([item.details['drawer'] for item in losers['tight']], ['N-08'])


class TestBatchDispatch(Workspace):
    def setUp(self):
        super().setUp()
        self.feed = {'batch': 'scarce-shipment', 'rows': [
            _row('desk-a', 'N-08', '寶', 'mirrored', ['宝', '异体', '孤模'], '孤模镜刻'),
            _row('desk-b', 'N-09', '寶', 'mirrored', ['宝', '异体'], '备用镜刻'),
            _row('desk-c', 'G-04', '寳', 'upright', ['宝', '异体'], '正向培训台'),
        ]}
        self.desk.stage(self.feed)
        self.desk.release({'batch': 'scarce-shipment', 'expected': 0, 'aliases': [], 'at': self.at})
        self.facts = {'orientation': 'mirrored', 'series': 'song', 'before_year': 1965,
                      'height_mm': 23.31, 'height_slack': 0.05,
                      'opens': self.at + 200, 'closes': self.at + 500}

    def ticket(self, request, query, *, opens=None, closes=None):
        facts = dict(self.facts)
        if opens is not None:
            facts['opens'] = opens
        if closes is not None:
            facts['closes'] = closes
        return {'at': self.at + 100, 'request': request, 'query': query,
                'facts': facts, 'limit': 6}

    def test_scarce_ticket_keeps_lone_drawer_when_loose_ticket_arrives_first(self):
        loose = self.ticket('loose-first', '宝 异体')
        tight = self.ticket('tight-second', '孤模')
        reply = self.desk.lookup_many({'queries': [loose, tight]}, self.reader)
        decisions = {entry['request']: entry for entry in reply['decisions']}
        self.assertEqual(decisions['tight-second']['rows'][0]['key'], 'desk-a')
        self.assertNotIn('BATCH_DRAWER_CONTENDED', decisions['tight-second']['filters'])
        loose_rows = {row['key'] for row in decisions['loose-first']['rows']}
        self.assertEqual(loose_rows, {'desk-b'})
        self.assertEqual(decisions['loose-first']['filters'].get('BATCH_DRAWER_CONTENDED'), 1)
        manifest = decisions['loose-first']['batch_allocation']
        self.assertEqual(manifest['granted_drawers'], ('N-09',))
        self.assertEqual(manifest['contended_drawers'], ('N-08',))
        self.assertEqual(manifest['considered_drawers'], ('N-08', 'N-09'))
        self.assertEqual(decisions['tight-second']['batch_allocation']['granted_drawers'], ('N-08',))

    def test_overlapping_tickets_never_share_a_drawer_but_disjoint_windows_reuse(self):
        overlap = self.desk.lookup_many({'queries': [
            self.ticket('first', '孤模'),
            self.ticket('second', '孤模', opens=self.at + 400, closes=self.at + 700),
        ]}, self.reader)
        second = overlap['decisions'][1]
        self.assertEqual(second['rows'], [])
        self.assertEqual(second['filters'].get('BATCH_DRAWER_CONTENDED'), 1)
        self.assertEqual(second['batch_allocation']['contended_drawers'], ('N-08',))

        reused = self.desk.lookup_many({'queries': [
            self.ticket('early', '孤模', opens=self.at + 200, closes=self.at + 300),
            self.ticket('later', '孤模', opens=self.at + 500, closes=self.at + 600),
        ]}, self.reader)
        for decision in reused['decisions']:
            self.assertEqual(decision['batch_allocation']['granted_drawers'], ('N-08',))
            self.assertEqual(decision['batch_allocation']['contended_drawers'], ())

    def test_pre_batch_reservation_is_deducted_for_the_whole_batch(self):
        self.desk.update({'event': 'prior-booking', 'kind': 'reservation', 'target': 'desk-a',
                          'revision': 1, 'at': self.at + 50,
                          'data': {'request': 'standing-loan',
                                   'opens': self.at + 100, 'closes': self.at + 900}})
        reply = self.desk.lookup_many({'queries': [
            self.ticket('tight', '孤模'),
            self.ticket('loose', '宝 异体'),
        ]}, self.reader)
        for decision in reply['decisions']:
            self.assertNotIn('N-08', decision['batch_allocation']['granted_drawers'])
        self.assertEqual(reply['decisions'][0]['status'], 'insufficient_evidence')
        self.assertEqual(reply['decisions'][1]['batch_allocation']['granted_drawers'], ('N-09',))

    def test_blocked_drawer_disappears_from_every_ticket(self):
        self.desk.update({'event': 'shelf-block', 'kind': 'block', 'target': 'desk-a',
                          'revision': 1, 'at': self.at + 50, 'data': {}})
        reply = self.desk.lookup_many({'queries': [
            self.ticket('tight', '孤模'),
            self.ticket('loose', '宝 异体'),
        ]}, self.reader)
        self.assertEqual(reply['decisions'][0]['rows'], [])
        self.assertEqual(reply['decisions'][1]['batch_allocation']['considered_drawers'], ('N-09',))

    def test_batch_replay_is_stable_and_a_faulty_ticket_does_not_cross_talk(self):
        loose = self.ticket('loose-1', '宝 异体')
        tight = self.ticket('tight-1', '孤模')
        first = self.desk.lookup_many({'queries': [loose, tight]}, self.reader)
        second = self.desk.lookup_many({'queries': [loose, tight]}, self.reader)
        self.assertEqual(stable(first['decisions']), stable(second['decisions']))

        broken = {**self.ticket('loose-2', '宝 异体'),
                  'facts': {**self.facts, 'undefined-runtime-fact': 1}}
        guarded = self.desk.lookup_many({'queries': [broken, self.ticket('tight-2', '孤模')]}, self.reader)
        self.assertEqual(guarded['decisions'][0]['error'], 'UNKNOWN_QUERY_FACT')
        self.assertEqual(guarded['decisions'][1]['status'], 'matched')
        self.assertEqual(guarded['decisions'][1]['rows'][0]['key'], 'desk-a')

    def test_new_edition_invalidates_old_placement_and_recomputes_the_batch(self):
        loose = self.ticket('loose-v1', '宝 异体')
        tight = self.ticket('tight-v1', '孤模')
        before = self.desk.lookup_many({'queries': [loose, tight]}, self.reader)
        self.assertEqual(before['decisions'][1]['batch_allocation']['granted_drawers'], ('N-08',))

        moved = [{**self.feed['rows'][0], 'revision': 2,
                  'fields': {**self.feed['rows'][0]['fields'], 'drawer': 'N-10'}}]
        self.desk.stage({'batch': 'drawer-move', 'rows': moved})
        self.desk.release({'batch': 'drawer-move', 'expected': 1, 'at': self.at + 150})

        after = self.desk.lookup_many({'queries': [
            self.ticket('loose-v2', '宝 异体'),
            self.ticket('tight-v2', '孤模'),
        ]}, self.reader)
        self.assertEqual(after['edition'], 2)
        self.assertEqual(after['decisions'][1]['batch_allocation']['granted_drawers'], ('N-10',))
        self.assertEqual(after['decisions'][0]['batch_allocation']['contended_drawers'], ('N-10',))

    def test_single_lookup_has_no_batch_manifest(self):
        answer = self.desk.lookup(self.ticket('solo', '孤模'), self.reader)
        self.assertNotIn('batch_allocation', answer)
        self.assertEqual(answer['rows'][0]['details']['drawer'], 'N-08')

    def test_coordinate_reads_drawers_from_accepted_decisions(self):
        # 端到端对象也能压回纯协调层，且只统计通过裁决的抽屉。
        with self.desk.store.transaction(write=True) as journal:
            from typecase.face_impressions.service import head
            from typecase.glyph_variants.service import prepare
            from typecase.drawer_locator.service import retrieve
            from typecase.orientation_check.service import decide
            from typecase.loan_desk_events.service import snapshot
            from typecase.primitives import RequestFrame
            edition = head(journal)
            message = self.ticket('probe', '宝 异体')
            frame = RequestFrame.read(message, self.reader)
            terms = prepare(frame, edition)
            live = snapshot(journal, edition, frame.at)
            policy = decide(retrieve(terms, edition, frame, live), live, frame, terms)
        tickets, claims = coordinate([{'frame': frame, 'policy': policy}], ())
        self.assertEqual(claims, ())
        self.assertEqual(tickets[0].drawers, ('N-08', 'N-09'))
        self.assertEqual(tickets[0].request, 'probe')
