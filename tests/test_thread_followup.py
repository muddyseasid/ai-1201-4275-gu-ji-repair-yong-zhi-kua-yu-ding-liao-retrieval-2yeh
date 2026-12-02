import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from repairpaper.desk import PaperDesk
from repairpaper.schema import PaperInquiry, RestorationReview
from repairpaper.bilingual_pulp import service


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'repair_sheet_supply.json').read_text(encoding='utf-8'))
FACTS = DATA['demand']['facts']
GLOSSARY = DATA['seed']['operations']['bilingual_pulp']


def extended_seed():
    # 在样本台账上补第二种纤维：词表词条、在库纸和替代边。
    seed = deepcopy(DATA['seed'])
    seed['command'] = 'thread-seed'
    seed['operations']['bilingual_pulp'].append(
        {'ref': 'mitumata-phrase', 'form': '三桠', 'expansions': ['三桠纤维纸'], 'scope': 'desk', 'priority': 4, 'starts': 19700})
    sheet = deepcopy(seed['operations']['sheet_stock'][1])
    sheet.update({'ref': 'mitumata-sheet', 'label': '三桠纤维手工纸', 'group': 'east',
                  'field': '三桠纤维纸 三桠 手工 顺纹。', 'keywords': ['三桠纤维纸'],
                  'pulp_code': 'mitumata', 'paper_family': 'third-family'})
    seed['operations']['sheet_stock'].append(sheet)
    seed['operations']['fiber_alias_graph'].append(
        {'ref': 'to-mitumata', 'starts': 19100, 'weight': 0.55, 'origin': 'kozo-old', 'target': 'mitumata', 'cost': 1, 'cap': 5})
    return seed


def abbreviation_seed():
    # 只在词条展开里才能被命中的纸：词表失效后语言通道即断。
    seed = deepcopy(DATA['seed'])
    seed['command'] = 'abbreviation-seed'
    paper = deepcopy(seed['operations']['sheet_stock'][0])
    paper.update({'ref': 'expansion-only', 'label': '修复专用补纸', 'field': '楮纤维修复纸 专用。',
                  'keywords': ['楮纤维修复纸'], 'grain': ['other'], 'pulp_code': 'kozo-old'})
    seed['operations']['sheet_stock'] = [paper]
    seed['operations']['grain_direction'] = [dict(seed['operations']['grain_direction'][0], unknown=True)]
    return seed


class TestThreadFollowup(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.directory = Path(root.name)
        self.desk = self.open_desk(extended_seed())

    def open_desk(self, seed, name='counter.sqlite'):
        desk = PaperDesk(self.directory / name)
        desk.publish(seed)
        return desk

    def ask(self, query, desk=None, thread='wo-1', at=20001, facts=None):
        request = {'query': query, 'at': at, 'actor': 'operator', 'scope': 'desk',
                   'facts': dict(FACTS if facts is None else facts)}
        if thread is not None:
            request['thread'] = thread
        return (desk or self.desk).lookup(request)

    def first_query(self, desk=None):
        return self.ask(DATA['demand']['query'], desk=desk, at=DATA['demand']['at'])

    def test_followup_order_is_signable(self):
        # 续查结果要能落成可签发的订料单。
        self.first_query()
        followup = self.ask('补 8 张')
        self.assertEqual(followup['context']['decision'], 'order-stock_ready')
        self.assertTrue(followup['result'])
        for line in followup['result']:
            self.assertIn('purchase_request', line)
        self.assertIn('conservation_order_receipt', followup['context'])

    def test_sheet_count_followup_keeps_previous_language(self):
        # 同工单只补张数、不重报纤维时，上一查的用纸语种不能丢。
        first = self.first_query()
        facts = {name: value for name, value in FACTS.items() if name != 'min_stock_sheets'}
        followup = self.ask('续查 min_stock_sheets=5', facts=facts)
        self.assertEqual(followup['context'].get('thread_clue'), 'carried')
        self.assertEqual(followup['context']['quantities'], {'min_stock_sheets': 5.0})
        for word in ('楮紙', 'こうぞ', 'kozo'):
            self.assertIn(word, followup['context']['rewritten'])
        self.assertEqual([row['ref'] for row in followup['result']], [row['ref'] for row in first['result']])

    def test_unrecognized_short_term_keeps_original_fiber_in_front(self):
        # 短词只是在补规格时，旧线索压住新词，原纤维纸霸占前排。
        self.first_query()
        followup = self.ask('薄叶')
        self.assertEqual(followup['context'].get('thread_clue'), 'carried')
        self.assertEqual(followup['result'][0]['ref'], 'replacement-a')
        self.assertEqual(followup['result'][0]['supplier_line']['fiber'], 'kozo-old')

    def test_stated_new_fiber_ranks_ahead_of_original(self):
        # 换纤维时写明新纤维，新纤维纸要排在原纤维纸前面。
        self.first_query()
        followup = self.ask('三桠')
        self.assertEqual(followup['context'].get('thread_clue'), 'replaced')
        refs = [row['ref'] for row in followup['result']]
        self.assertEqual(refs[0], 'mitumata-sheet')
        self.assertEqual(followup['result'][0]['supplier_line']['fiber'], 'mitumata')
        self.assertLess(refs.index('mitumata-sheet'), refs.index('replacement-a'))

    def test_dropped_clue_does_not_retain_original_fiber_language(self):
        # 丢掉旧线索后，后续续查不再保留原纤维的用纸语种。
        self.first_query()
        self.ask('三桠')
        followup = self.ask('薄叶', at=20002)
        self.assertEqual(followup['context'].get('thread_clue'), 'carried')
        rewritten = followup['context']['rewritten']
        self.assertIn('三桠', rewritten)
        self.assertNotIn('楮紙', rewritten)
        self.assertNotIn('kozo', rewritten)

    def test_clue_chain_survives_multiple_followups(self):
        self.first_query()
        self.ask('补 8 张', at=20001)
        third = self.ask('再补 2 张', at=20002)
        self.assertEqual(third['context'].get('thread_clue'), 'carried')
        self.assertIn('楮紙', third['context']['rewritten'])
        self.assertIn('kozo', third['context']['rewritten'])

    def test_clue_does_not_cross_threads(self):
        self.first_query()
        other = self.ask('补 8 张', thread='wo-2')
        self.assertNotIn('thread_clue', other['context'])
        self.assertEqual(other['context']['rewritten'], '补 8 张')
        anonymous = self.ask('补 8 张', thread=None, at=20003)
        self.assertNotIn('thread_clue', anonymous['context'])
        self.assertEqual(anonymous['context']['rewritten'], '补 8 张')

    def test_glossary_update_blocks_stale_abbreviation(self):
        # 词表更新使旧简称的释义失效，续查不能再用它签单。
        desk = self.open_desk(abbreviation_seed(), 'abbreviation.sqlite')
        first = self.ask('楮紙', desk=desk, at=20000)
        self.assertEqual([row['ref'] for row in first['result']], ['expansion-only'])
        self.assertEqual(first['context']['decision'], 'order-stock_ready')
        desk.publish({'command': 'glossary-revamp', 'expected': 1, 'reason': '词表更新',
                      'operations': {'bilingual_pulp': [{'ref': 'desk-phrase', 'delete': True}]}})
        followup = self.ask('补 8 张', desk=desk, at=20002)
        self.assertEqual(followup['result'], [])
        self.assertEqual(followup['context']['decision'], 'order-stock_no_action')
        self.assertNotIn('desk-phrase', followup['context'].get('glossary_rules', []))


class TestFollowupLanguage(TestCase):
    def followup(self, query, clue, rows=None):
        request = {'query': query, 'at': 20001, 'actor': 'operator', 'scope': 'desk',
                   'thread': 'wo-1', 'facts': {}}
        frame = RestorationReview(PaperInquiry.parse(request), previous_order={'clue': clue})
        service.evaluate(frame, GLOSSARY if rows is None else rows)
        return frame

    def test_carried_clue_merges_previous_language(self):
        frame = self.followup('补 8 张', '楮紙 こうぞ kozo 顺纹 20 gsm')
        self.assertEqual(frame.supplier_trace['thread_clue'], 'carried')
        for token in ('楮紙', 'kozo', '楮纤维修复纸'):
            self.assertIn(token, frame.fiber_terms)
        self.assertEqual(frame.supplier_trace['remember'], '楮紙 こうぞ kozo 顺纹 20 gsm 补 8 张')
        self.assertFalse(frame.internal.get('fiber_switch'))

    def test_stated_fiber_replaces_clue(self):
        frame = self.followup('kozo', '楮紙 こうぞ 顺纹')
        self.assertEqual(frame.supplier_trace['thread_clue'], 'replaced')
        self.assertNotIn('楮紙', frame.fiber_terms)
        self.assertEqual(frame.supplier_trace['remember'], 'kozo')
        self.assertTrue(frame.internal['fiber_switch'])

    def test_re_resolution_uses_current_glossary(self):
        # 词条换版后，续查按新词表展开上一查的语种，旧释义不得沿用。
        swapped = [dict(GLOSSARY[0], expansions=['楮纸库存', 'longfiber']), GLOSSARY[1]]
        frame = self.followup('补 8 张', '楮紙 こうぞ kozo 顺纹 20 gsm', rows=swapped)
        self.assertIn('楮纸库存', frame.fiber_terms)
        self.assertNotIn('楮纤维修复纸', frame.fiber_terms)

    def test_invalidated_abbreviation_loses_its_expansion(self):
        frame = self.followup('补 8 张', '楮紙 こうぞ kozo 顺纹 20 gsm', rows=[GLOSSARY[1]])
        self.assertNotIn('楮纤维修复纸', frame.fiber_terms)
        self.assertNotIn('desk-phrase', frame.supplier_trace['glossary_rules'])
