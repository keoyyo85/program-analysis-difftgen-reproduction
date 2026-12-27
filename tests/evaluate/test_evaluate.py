import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from interfaces.a_contract import validate_a
from modules.a.string_strategy import analyze
from modules.b import batch, oracle, reduction
from modules.b.values import same_value
from modules.c.evaluate import request_for, summarize
from scripts.prepare_evaluate import reverse_file

ROOT=Path(__file__).resolve().parents[2]


class StringStrategyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.req=request_for('incomplete',14101,'full',36)
        cls.result=analyze(cls.req,ROOT,Path(cls.tmp.name)/'parser')
    @classmethod
    def tearDownClass(cls): cls.tmp.cleanup()

    def test_content_association_and_distinct_per_side_source(self):
        a=validate_a(self.result); ch=a['changes'][0]
        self.assertEqual(a['support_status'],'partial')
        self.assertEqual(ch['method']['name'],'getPrefixLength')
        self.assertEqual(ch['after']['association']['parameter'],'fileName')
        self.assertNotEqual(ch['before']['text'],ch['after']['text'])
        self.assertIn('Math.min(posUnix, posWin) + 1',ch['before']['text'])
        self.assertIn('hostnamePart',ch['after']['text'])
        self.assertTrue(ch['before']['controlled_ranges']['branch_inventory'])
        self.assertEqual(len(a['candidates']),36)

    def test_grammar_boundaries_dedup_and_truncation(self):
        a=self.result;values=[c['arguments'][0]['value'] for c in a['candidates']]
        self.assertEqual(len(values),len(set(values)))
        # Derived by the generic declared grammar (separator x2, component, suffix).
        self.assertIn('//./a',values);self.assertIn('\\\\.\\a',values)
        self.assertIn('//a/a',values)
        self.assertGreater(a['generation']['truncated_attempts'],0)
        self.assertTrue(all(c['validation']['oracle_used'] is False for c in a['candidates']))

    def test_oracle_field_rejected_before_source_read(self):
        bad=dict(self.req,reference_source='DO_NOT_OPEN')
        with self.assertRaises(ValueError):analyze(bad,ROOT,Path(self.tmp.name)/'invalid')
        bad=copy.deepcopy(self.req);bad['config']['expected_output']=-1
        with self.assertRaises(ValueError):analyze(bad,ROOT,Path(self.tmp.name)/'invalid2')

    def test_seed_repeatability_and_ablation(self):
        a=analyze(self.req,ROOT,Path(self.tmp.name)/'again')
        self.assertEqual(a['candidates'],self.result['candidates'])
        random_req=request_for('incomplete',14101,'random',36)
        b=analyze(random_req,ROOT,Path(self.tmp.name)/'random')
        self.assertNotEqual([c['arguments'] for c in a['candidates']],[c['arguments'] for c in b['candidates']])
        seed_req=request_for('incomplete',14101,'seeds',36)
        self.assertEqual(len(analyze(seed_req,ROOT,Path(self.tmp.name)/'seed')['candidates']),6)

    def test_unchanged_target_not_inferred_interprocedurally(self):
        req=copy.deepcopy(self.req)
        req['target_signature']='org.apache.commons.io.FilenameUtils#normalize(java.lang.String)'
        a=analyze(req,ROOT,Path(self.tmp.name)/'unsupported')
        self.assertEqual(a['support_status'],'unsupported');self.assertEqual(a['candidates'],[])


class IntegrationFixTests(unittest.TestCase):
    def test_array_equality_preserves_nested_boolean_integer_types(self):
        self.assertFalse(same_value([False], [0]))
        self.assertTrue(same_value([False], [False]))
    def test_original_source_blob_identity(self):
        for role,prefix in [('before','51a128bc633'),('reference','30f2343e42d')]:
            data=(ROOT/'cases/real/vul4j14'/role/'FilenameUtils.java').read_bytes()
            blob=hashlib.sha1(('blob '+str(len(data))+'\0').encode()+data).hexdigest()
            self.assertTrue(blob.startswith(prefix))

    def test_unicode_reduction_does_not_index_utf16_as_codepoints(self):
        transformed=reduction._transforms('java.lang.String','😀')
        self.assertIn(('delete_one_at0',''),transformed)
        self.assertFalse(reduction.within_constraints('java.lang.String','😀',{'java.lang.String':{'max_length':1}})[0])

    def test_incomplete_reduction_preserves_classification(self):
        versions={r:{'status':'return','value':v,'class_loading_verified':True} for r,v in [('before',4),('patch',4),('reference',-1)]}
        cfg={'_reduction_classification':'patch_incomplete'}
        self.assertTrue(reduction._preserves_property(cfg,versions,-1)[0])
        versions['before']['value']=-1
        self.assertFalse(reduction._preserves_property(cfg,versions,-1)[0])

    def test_statistics_separate_unknown_and_synthetic(self):
        rows=[dict(mode='full',seed=1,oracle_reliable=True,label='synthetic_wrong',detected=True,generation_seconds=1,execution_seconds=2),
              dict(mode='full',seed=1,oracle_reliable=True,label='developer_fix_control',detected=False,generation_seconds=1,execution_seconds=2),
              dict(mode='full',seed=1,oracle_reliable=False,label='oracle_unavailable',detected=False,generation_seconds=1,execution_seconds=2)]
        s=summarize(rows)
        self.assertEqual(s['modes']['full']['synthetic_patch_detection_rate'],1)
        self.assertIsNone(s['modes']['full']['control_false_alarm_rate'])
        self.assertEqual(s['modes']['full']['control_observed_false_alarms'],0)
        self.assertEqual(len(s['no_reliable_oracle_runs']),1)
        self.assertIsNone(s['real_author_wrong_patch_detection_rate'])

    def test_batch_three_classes_actual_load_and_typed_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);versions={}
            for role,op in [('before','>5'),('patch','>=5'),('reference','>=6')]:
                d=root/role;d.mkdir();src=d/'T.java'
                src.write_text('public class T { public static boolean f(int n) { return n'+op+'; }}')
                versions[role]={'source_abs':src}
            method={'class_name':'T','name':'f','signature':'T#f(int)','parameters':[{'name':'n','java_type':'int','varargs':False}], 'return_type':'boolean','is_static':True}
            c={'case_id':'test','candidate_id':'c','method':method,'arguments':[{'name':'n','java_type':'int','value':5}]}
            cfg={'versions':versions,'_deps':[],'java':{'java':'java','javac':'javac'},'timeouts':{'compile_s':30,'run_s':5}}
            c2=copy.deepcopy(c);c2['candidate_id']='c2';c2['arguments'][0]['value']=6
            states=batch.prepare(cfg,[c,c2],root/'build')
            ex=batch.observe(cfg,states,c,0,root/'observation')
            self.assertEqual([ex['versions'][r]['value'] for r in ('before','patch','reference')],[False,True,False])
            self.assertTrue(all(v['class_loading_verified'] for v in ex['versions'].values()))
            self.assertEqual(len({v['class_sha256_from_disk'] for v in ex['versions'].values()}),3)
            with self.assertRaises(ValueError):batch.observe_many(cfg,states,[c,c2],[0,1],root/'not-authorized')
            cfg['_deterministic_batch_safe']=True
            many=batch.observe_many(cfg,states,[c,c2],[0,1],root/'many')
            self.assertEqual([[x['versions'][r]['value'] for r in ('before','patch','reference')] for x in many],
                             [[False,True,False],[True,True,True]])
            self.assertIsNone(many[0]['versions']['before']['run']['duration_ms'])


if __name__=='__main__':unittest.main()

