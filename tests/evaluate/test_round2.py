import copy
import difflib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from interfaces.a_contract import validate_a
from modules.a.string_strategy import analyze
from modules.b import reduction, values
from modules.c.evaluate import request_for, summarize

ROOT=Path(__file__).resolve().parents[2]


class Round2Tests(unittest.TestCase):
    def test_ablations_have_independent_mechanisms(self):
        with tempfile.TemporaryDirectory() as tmp:
            a={m:analyze(request_for('regression',14101,m,36),ROOT,Path(tmp)/m) for m in ('full','no_impact','no_neighbours')}
        g={m:x['generation']['mechanisms'] for m,x in a.items()}
        self.assertEqual(g['full']['raw_pool_sha256'],g['no_impact']['raw_pool_sha256'])
        self.assertEqual(g['full']['guidance_features_sha256'],g['no_neighbours']['guidance_features_sha256'])
        self.assertEqual([(g[m]['impact_guidance'],g[m]['systematic_neighbours']) for m in a],[(True,True),(False,True),(True,False)])
        self.assertNotEqual([c['arguments'] for c in a['full']['candidates']],[c['arguments'] for c in a['no_impact']['candidates']])
        rules={p['rule'] for c in a['no_neighbours']['candidates'] for p in c['provenance']}
        self.assertFalse(any('neighbour' in rule or rule=='embedded_component_boundary' for rule in rules))
        features=g['full']['guidance_features']
        self.assertTrue(any(f['boundary']==1 and f['parameter']=='fileName' and f['measure']=='component_length' and f['location']['start_line']==685 for f in features))
        self.assertTrue(a['full']['changes'][0]['impact']['sides']['after']['changed_nodes'])
        for x in a.values():validate_a(x)

    def test_changed_source_threshold_actually_changes_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);before='public class T { public static int f(String s) { int n=0; n=s.length(); if(n>3) return 1; return 0; } }\n'
            (d/'before.java').write_text(before)
            outputs=[]
            for threshold in (5,9):
                after=before.replace('>3','>='+str(threshold))
                (d/'patch.java').write_text(after)
                (d/'diff').write_text(''.join(difflib.unified_diff(before.splitlines(True),after.splitlines(True),fromfile='before.java',tofile='patch.java')))
                req={'schema_version':'a.request.string.v2','case_id':'audit-threshold','case_kind':'teaching','before_source':'before.java','patch_source':'patch.java','diff_path':'diff','target_signature':'T#f(java.lang.String)',
                  'config':{'seed':1,'budget':16,'max_length':20,'seed_inputs':[],'mode':'full'}}
                result=validate_a(analyze(req,d,d/('evidence'+str(threshold))))
                outputs.append(result)
                self.assertTrue(any(len(c['arguments'][0]['value'])==threshold and any(p['rule']=='changed_parameter_length_neighbour' for p in c['provenance']) for c in result['candidates']))
                self.assertEqual({f['boundary'] for f in result['generation']['mechanisms']['guidance_features']},{3,threshold})
            self.assertNotEqual([c['arguments'] for c in outputs[0]['candidates']],[c['arguments'] for c in outputs[1]['candidates']])

    def test_empty_null_missing_and_invalid_are_distinct(self):
        for t in ('int[]','boolean[]','java.lang.String[]'):
            values.validate_java_value(t,[])
            self.assertIn('{}',values.java_expression(t,[]))
            self.assertFalse(reduction.within_constraints(t,[],{t:{'min_length':1}})[0])
            for x in (None,{},'[]'):
                with self.assertRaises(values.ValueErrorB):values.validate_java_value(t,x)
        with self.assertRaises(values.ValueErrorB):values.validate_java_value('int[]',[True])
        c={'method':{'parameters':[{'name':'xs','java_type':'int[]'}]},'arguments':[{'name':'xs','java_type':'int[]','value':[]}]}
        values.validate_input_preconditions({},c)
        with self.assertRaisesRegex(values.ValueErrorB,'input_precondition'):
            values.validate_input_preconditions({'reduction':{'constraints':{'int[]':{'min_length':1}}}},c)
        with self.assertRaises(KeyError):values.arguments_from_a({'arguments':[{'name':'a','java_type':'int[]'}],'method':{'parameters':[{'name':'a','java_type':'int[]'}]}})

    def test_failure_rows_remain_in_overall_denominator(self):
        row=dict(mode='full',seed=1,oracle_reliable=True,label='synthetic_wrong',detected=True,generation_seconds=1,execution_seconds=2,run_status='completed',execution_succeeded=True,support_status='partial',case_id='ok')
        rows=[row]+[dict(row,case_id=status,oracle_reliable=False,detected=False,execution_succeeded=False,run_status=status,support_status='unsupported' if status=='unsupported' else 'partial') for status in ('unsupported','timeout','failure','unknown')]
        s=summarize(rows)['modes']['full']
        self.assertEqual(s['coverage']['total_configured_runs'],5)
        self.assertEqual(s['coverage']['supported_runs'],4)
        self.assertEqual(s['synthetic_all_configured_denominator'],5)
        self.assertEqual(s['synthetic_supported_evaluated_denominator'],1)
        self.assertEqual(s['confirmed_detection_fraction_over_configured'],.2)
        self.assertEqual([s['coverage'][k+'_runs'] for k in ('unsupported','timeout','failed','unknown')],[1,1,1,1])

    def test_timeout_and_execution_failure_never_fixed_point(self):
        c={'method':{'parameters':[{'name':'n','java_type':'int'}]},'arguments':[{'name':'n','java_type':'int','value':10}]}
        versions={r:{'status':'return','value':v,'class_loading_verified':True} for r,v in [('before',0),('patch',1),('reference',0)]}
        cfg={'reduction':{'enabled':True,'max_attempts':3},'target':{},'versions':{},'oracle':{}}
        for failure in ('timeout','compile_error'):
            failed=copy.deepcopy(versions);failed['patch']['status']=failure
            with tempfile.TemporaryDirectory() as tmp, patch.object(reduction,'_replay',side_effect=[failed,versions]):
                report=reduction.reduce_candidate(cfg,c,{'input_values':[10],'versions':versions},{'status':'evaluated','classification':'patch_regression'},Path(tmp))
            self.assertEqual(report['stop_reason'],'timeout' if failure=='timeout' else 'execution_failed')
            self.assertFalse(report['local_fixed_point']);self.assertTrue(report['final_replay_verified'])


if __name__=='__main__':unittest.main()
