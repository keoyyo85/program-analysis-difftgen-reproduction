import copy,difflib,json,tempfile,unittest
from pathlib import Path
from modules.a.adaptive_strategy import analyze
from modules.a.string_strategy import analyze as full
from modules.c.evaluate import request_for
from interfaces.a_contract import validate_a
ROOT=Path(__file__).resolve().parents[2]

class AdaptiveTests(unittest.TestCase):
 def test_source_boundaries_expand_characters_without_oracle(self):
  with tempfile.TemporaryDirectory() as tmp:
   d=Path(tmp);before='public class T { public static int f(String s) { if(s.length()>8) return 1; return 0; }}\n'
   after=before.replace('>8','>=10')
   for name,text in [('before.java',before),('patch.java',after),('patch.diff',''.join(difflib.unified_diff(before.splitlines(True),after.splitlines(True),fromfile='before.java',tofile='patch.java')))]: (d/name).write_text(text)
   req={'schema_version':'a.request.string.v2','case_id':'adaptive-mechanism-teaching','case_kind':'teaching','before_source':'before.java','patch_source':'patch.java','diff_path':'patch.diff','target_signature':'T#f(java.lang.String)','config':{'mode':'adaptive','seed':14101,'budget':36,'max_length':16,'seed_inputs':[],'alphabet':['a','.','-'],'separators':['/','\\'],'max_component_length':2}}
   a=validate_a(analyze(req,d,d/'parse'));values=[c['arguments'][0]['value'] for c in a['candidates']]
   self.assertTrue(any(v=='.'*n for v in values for n in (8,9,10)))
   self.assertEqual(set(a['generation']['adaptive']['source_lengths']),{7,8,9,10,11})
   self.assertLessEqual(len(values),36);self.assertEqual(len(values),len(set(values)))
   self.assertTrue(all(len(v)<=16 for v in values))
   rules=[p for c in a['candidates'] for p in c['provenance'] if p['rule']=='adaptive_representative_length_expansion']
   self.assertTrue(rules);self.assertTrue(all(p['detail']['source_feature']['location']['start_line']==1 for p in rules))
   bad=copy.deepcopy(req);bad['reference_source']='never-read'
   with self.assertRaises(ValueError):analyze(bad,d,d/'bad')
 def test_current_case_has_no_manufactured_gain(self):
  with tempfile.TemporaryDirectory() as tmp:
   req=request_for('regression',14101,'adaptive',36);a=analyze(req,ROOT,Path(tmp)/'a')
   req['config']['mode']='full';b=full(req,ROOT,Path(tmp)/'b')
   self.assertEqual(a['generation']['adaptive']['new_unique_proposals'],0)
   self.assertEqual([c['arguments'] for c in a['candidates']],[c['arguments'] for c in b['candidates']])
 def test_zero_budget_and_resource_bounds(self):
  with tempfile.TemporaryDirectory() as tmp:
   a=analyze(request_for('regression',14101,'adaptive',0),ROOT,Path(tmp))
   self.assertEqual(a['candidates'],[])

if __name__=='__main__':unittest.main()
