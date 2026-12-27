"""Reproducible patch evaluation: A generation -> B replay -> C statistics."""
import argparse
import csv
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
from interfaces.a_contract import validate_a
from modules.a.string_strategy import analyze
from modules.a.adaptive_strategy import analyze as adaptive_analyze
from modules.b import batch, executor, oracle, reduction
from modules.b.config import load_config, check_source_hashes
from modules.b.report import build_execution_document, execution_status, reduction_summary, write_json
from modules.b.values import java_string_literal

CASE=ROOT/'cases/real/vul4j14'
DEPENDENCY=ROOT/'work/dependencies/commons-io-2.7.jar'
MODES=['random','no_impact','no_neighbours','full']
SEEDS=[14101,14202,14303]
WRONG={'patch_regression','patch_incomplete','patch_new_divergence'}


def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def request_for(kind,seed,mode,budget):
    variant='incomplete' if kind=='unknown-oracle' else kind
    return {'schema_version':'a.request.string.v2','case_id':'vul4j14-'+kind,'case_kind':'real',
      'before_source':str(CASE/'before/FilenameUtils.java'), 'patch_source':str(CASE/variant/'FilenameUtils.java'),
      'diff_path':str(CASE/variant/'patch.diff'),
      'target_signature':'org.apache.commons.io.FilenameUtils#getPrefixLength(java.lang.String)',
      'config':{'seed':seed,'budget':budget,'max_length':32,'max_component_length':2,
       'mode':mode,'alphabet':['a','.','-'],'separators':['/','\\'],
       'seed_inputs':['','a','/a','a/b','//server/a','\\\\server\\a']}}


def cfg_for(kind,analysis_path,out):
    variant='incomplete' if kind=='unknown-oracle' else kind
    trusted=kind!='unknown-oracle'
    item=lambda p: {'source_path':str(p),'expected_sha256':sha(p)}
    versions={'before':item(CASE/'before/FilenameUtils.java'), 'patch':item(CASE/variant/'FilenameUtils.java'),
              'reference':item(CASE/'reference/FilenameUtils.java') if trusted else None}
    cfg={'schema_version':'b.run.v1','case_id':'vul4j14-'+kind,'case_kind':'real','run_tag':'evaluation-'+kind,
      'analysis_path':str(analysis_path),'source_role_map':{'before_source':str(CASE/'before/FilenameUtils.java'),
          'patch_source':str(CASE/variant/'FilenameUtils.java'),'diff_path':str(CASE/variant/'patch.diff')},
      'versions':versions,'oracle':{'kind':'reference_implementation','trusted':trusted,
          'provenance':'Vul4J-14 human_patch commit 2736b6fe0b3fa22ec8e2b4184897ecadb021fc78; unmodified full developer source, recorded blob+SHA256',
          'provenance_sha256_verified':trusted},
      'target':{'class_name':'org.apache.commons.io.FilenameUtils','method_name':'getPrefixLength','return_type':'int',
          'is_static':True,'parameters':[{'name':'fileName','java_type':'java.lang.String'}]},
      'dependencies':[{'path':str(DEPENDENCY),'sha256':'4547858fff38bbf15262d520685b184a3dce96897bc1844871f055b96e8f6e95'}],
      'timeouts':{'compile_s':60,'run_s':5},'java':{'java':'java','javac':'javac'},
      'reduction':{'enabled':True,'max_attempts':24,'constraints':{'java.lang.String':{'min_length':0,'max_length':32}}},
      'statistics_eligible':False,'statistics_note':'B never self-authorizes statistics; C reports labelled strata separately'}
    write_json(out,cfg)
    return load_config(out,ROOT)


def command_log(cmd,cwd,out,timeout=90):
    rec=executor._run(cmd,cwd,timeout)
    executor._write_logs(out,{'command':rec})
    return {k:v for k,v in rec.items() if k not in ('stdout','stderr')}


def original_suite(cfg,states,out):
    """Whole unchanged original FilenameUtilsTestCase, never a surrogate test list."""
    result={}; out.mkdir(parents=True,exist_ok=False)
    deps=[DEPENDENCY,ROOT/'work/DiffTGen/lib/junit-4.11.jar',ROOT/'work/DiffTGen/lib/hamcrest-all-1.3.jar']
    for role,state in states.items():
        if state is None: continue
        d=out/role;d.mkdir();classes=state['dir']/'classes';tc=state['dir']/'original-test-classes';tc.mkdir()
        cp=os.pathsep.join(map(str,[classes,*deps]))
        comp=command_log(['javac','-encoding','UTF-8','-cp',cp,'-d',tc,
             CASE/'original-tests/FilenameUtilsTestCase.java', CASE/'original-tests/TestUtils.java'],ROOT,d/'compile')
        run=None
        if comp['exit_code']==0:
            run=command_log(['java','-Xmx256m','-cp',os.pathsep.join(map(str,[classes,tc,*deps])),
                 'org.junit.runner.JUnitCore','org.apache.commons.io.FilenameUtilsTestCase'],ROOT,d/'run')
        result[role]={'compile':comp,'run':run,'passed':bool(run is not None and run['exit_code']==0 and not run['timed_out'])}
    write_json(out/'result.json',result);return result


def regression_test(cfg,states,report,out):
    out.mkdir(parents=True,exist_ok=False)
    value=report['final_input'][0]
    expected=report['original_observations']['reference']['value']
    source='''// Generated from actual B reference observation; not a hand-written answer.
import org.junit.Test;
import static org.junit.Assert.assertEquals;
public class GeneratedRegressionTest {
 @Test public void counterexample() {
  assertEquals(%d, org.apache.commons.io.FilenameUtils.getPrefixLength(%s));
 }
}
'''%(expected,java_string_literal(value))
    src=out/'GeneratedRegressionTest.java';src.write_text(source,encoding='utf-8')
    deps=[DEPENDENCY,ROOT/'work/DiffTGen/lib/junit-4.11.jar',ROOT/'work/DiffTGen/lib/hamcrest-all-1.3.jar']
    replay={}
    for role,state in states.items():
        if state is None: continue
        classes=state['dir']/'classes';tc=state['dir']/'generated-test-classes';tc.mkdir()
        cp=os.pathsep.join(map(str,[classes,*deps]))
        comp=command_log(['javac','-encoding','UTF-8','-cp',cp,'-d',tc,src],ROOT,out/role/'compile')
        run=None
        if comp['exit_code']==0:
            run=command_log(['java','-cp',os.pathsep.join(map(str,[classes,tc,*deps])),
                 'org.junit.runner.JUnitCore','GeneratedRegressionTest'],ROOT,out/role/'run')
        replay[role]={'compile':comp,'run':run}
    write_json(out/'replay.json',replay)
    assert replay['reference']['run']['exit_code']==0 and replay['patch']['run']['exit_code']!=0


def summarize(rows):
    summary={}
    for mode in dict.fromkeys(MODES+[r['mode'] for r in rows]):
        selected=[r for r in rows if r['mode']==mode and r['oracle_reliable']]
        bad=[r for r in selected if r['label']=='synthetic_wrong'];good=[r for r in selected if r['label']=='developer_fix_control']
        byseed={}
        for seed in sorted({r['seed'] for r in selected}):
            b=[r for r in bad if r['seed']==seed];g=[r for r in good if r['seed']==seed]
            byseed[str(seed)]={'synthetic_detection':sum(r['detected'] for r in b),'synthetic_denominator':len(b),
                'false_alarms_on_developer_control':sum(r['detected'] for r in g),'correct_control_denominator':len(g)}
        all_rows=[r for r in rows if r['mode']==mode]
        all_bad=[r for r in all_rows if r['label']=='synthetic_wrong']
        counts={'total_configured_runs':len(all_rows),'unique_variants':len({r.get('case_id',r['label']) for r in all_rows}),
          'supported_runs':sum(r.get('support_status','partial') in ('supported','partial') for r in all_rows),
          'successful_execution_runs':sum(r.get('execution_succeeded',r['oracle_reliable']) for r in all_rows),
          'confirmed_detection_runs':sum(r['detected'] for r in all_rows),
          'unsupported_runs':sum(r.get('run_status')=='unsupported' for r in all_rows),
          'timeout_runs':sum(r.get('run_status')=='timeout' for r in all_rows),
          'failed_runs':sum(r.get('run_status')=='failure' for r in all_rows),
          'unknown_runs':sum(r.get('run_status')=='unknown' or (not r['oracle_reliable'] and r.get('run_status') is None) for r in all_rows),
          'oracle_evaluated_runs':len(selected)}
        summary[mode]={'per_seed':byseed,'coverage':counts,
           'synthetic_patch_detection_rate':sum(r['detected'] for r in bad)/len(bad) if bad else None,
           'synthetic_supported_evaluated_denominator':len(bad),'synthetic_all_configured_denominator':len(all_bad),
           'confirmed_detection_fraction_over_configured':sum(r['detected'] for r in all_bad)/len(all_bad) if all_bad else None,
           'control_false_alarm_rate':None,
           'control_observed_false_alarms':sum(r['detected'] for r in good),'control_repeated_observations':len(good),
           'control_unique_patches':len({r.get('case_id','identity-control') for r in good}),
           'false_alarm_limitation':'one identity developer-fix control; insufficient independent correct patches to estimate general FPR',
           'mean_generation_seconds':statistics.mean([r['generation_seconds'] for r in selected]) if selected else None,
           'mean_execution_seconds':statistics.mean([r['execution_seconds'] for r in selected]) if selected else None,
           'execution_seconds_stdev':statistics.stdev([r['execution_seconds'] for r in selected]) if len(selected)>1 else 0}
    return {'scope':'one Vul4J security issue; two AI-assisted synthetic wrong patches + one developer-fix control; repetitions are not new cases',
       'real_author_wrong_patch_detection_rate':None,'reason_no_real_author_wrong_rate':'no new real author wrong patches in this stratum; Lang51 is historical baseline only',
       'no_reliable_oracle_runs':[r for r in rows if not r['oracle_reliable']],
       'overall_coverage':{'total_configured_runs':len(rows),
          'supported_runs':sum(r.get('support_status','partial') in ('supported','partial') for r in rows),
          'successful_execution_runs':sum(r.get('execution_succeeded',r['oracle_reliable']) for r in rows),
          'confirmed_detection_runs':sum(r['detected'] for r in rows),
          **{name+'_runs':sum(r.get('run_status')==name for r in rows) for name in ('unsupported','timeout','failure','unknown')}},
       'cost_policy':'generation and actual per-arm fresh-JVM execution measured separately; shared per-seed build costs recorded in batch manifests, not hidden or claimed as per-arm wall time',
       'modes':summary}




def run_case(args,out,rows,original,reduced,seed,kind):
    d=out/f'{kind}-{seed}';d.mkdir();analyses={};times={};all_candidates=[];indexes={};modes=args.modes.split(',')
    active_modes=['full'] if kind=='unknown-oracle' else modes
    for mode in active_modes:
        md=d/mode;md.mkdir();req=request_for(kind,seed,mode,args.budget);write_json(md/'request.json',req)
        t=time.monotonic();a=validate_a((adaptive_analyze if mode=='adaptive' else analyze)(req,ROOT,md/'parser'));times[mode]=time.monotonic()-t
        write_json(md/'analysis.json',a);analyses[mode]=a
        indexes[mode]=list(range(len(all_candidates),len(all_candidates)+len(a['candidates'])))
        all_candidates+=a['candidates']
    assert all_candidates,'no generated candidates'
    first=active_modes[0];cfg=cfg_for(kind,d/first/'analysis.json',d/'b-config.json')
    check_source_hashes(cfg,analyses[first])
    # getPrefixLength and its selected helper chain only read immutable
    # String/static constants. Other targets must use B's default fresh JVM.
    cfg['_deterministic_batch_safe']=True
    t=time.monotonic();states=batch.prepare(cfg,all_candidates,d/'build');build_seconds=time.monotonic()-t
    for role,state in states.items():
        if state:
            dest=d/'compile-logs'/role;dest.parent.mkdir(exist_ok=True);shutil.copytree(state['dir']/'logs',dest)
    if kind not in original:
        original[kind]=original_suite(cfg,states,d/'original-suite')
    for mode in active_modes:
        a=analyses[mode];results=[];observations=[];t=time.monotonic()
        arm_observations=batch.observe_many(cfg,states,all_candidates,indexes[mode],d/mode/'observations')
        for local,index in enumerate(indexes[mode]):
            candidate=all_candidates[index]
            ex=arm_observations[local]
            judgement=oracle.evaluate(cfg,ex);observations.append((candidate,ex,judgement))
            v={r:{k:val for k,val in obs.items() if k not in ('compile','runner_compile')} for r,obs in ex['versions'].items()}
            results.append({'candidate_id':candidate['candidate_id'],'execution_status':execution_status(v),
               'versions':v,'oracle':judgement,'reduction':{'status':'not_run_in_batch'},'evidence':{'arguments':candidate['arguments']}})
        elapsed=time.monotonic()-t
        write_json(d/mode/'execution.json',build_execution_document(cfg,results))
        bad=[x for x in observations if x[2]['classification'] in WRONG]
        all_determined=all(x[2]['status']=='evaluated' for x in observations)
        row={'case_id':cfg['case_id'],'case_variant':kind,'seed':seed,'mode':mode,'candidate_count':len(results),
          'label':'synthetic_wrong' if kind in ('incomplete','regression') else 'developer_fix_control' if kind=='upstream' else 'oracle_unavailable',
          'oracle_reliable':all_determined,'detected':bool(bad),'wrong_observations':len(bad),
          'generation_seconds':round(times[mode],6),'execution_seconds':round(elapsed,6),'shared_build_seconds':round(build_seconds,6),
          'original_suite_patch_passed':original[kind]['patch']['passed'],'path':str(d/mode)}
        statuses=[v['status'] for _,ex,_ in observations for v in ex['versions'].values() if v['status']!='not_configured']
        row['support_status']=a['support_status']
        row['execution_succeeded']=bool(observations) and all(s=='return' for s in statuses)
        row['run_status']=('timeout' if 'timeout' in statuses else 'failure' if any(s!='return' for s in statuses)
          else 'unknown' if not all_determined else 'completed')
        rows.append(row);write_json(out/'rows.json',rows)
        print(json.dumps(row),flush=True)
        if mode=='full' and bad and kind not in reduced and not args.skip_reduction:
            candidate,ex,judgement=bad[0]
            report=reduction.reduce_candidate(cfg,candidate,ex,judgement,d/'reduction-work')
            write_json(d/'reduction.json',report)
            # Save all replay command/stream logs, without repeated source/classes.
            for log in (d/'reduction-work').rglob('logs/*'):
                if log.is_file():
                    dest=d/'reduction-logs'/log.relative_to(d/'reduction-work');dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(log,dest)
            regression_test(cfg,states,report,d/'generated-test')
            reduced.add(kind)
    write_json(d/'batch-manifest.json',{'shared_build_seconds':build_seconds,'separate_JVM_per_version_per_arm':True,
         'per_input_wall_time_measured':False,'batch_reason':'reviewed deterministic read-only String method; default B executor unchanged',
         'no_cross_version_compiled_directory':True,'original_test_source_sha256':sha(CASE/'original-tests/FilenameUtilsTestCase.java'),
         'full_label': 'partial domain grammar guidance; no path proof'})


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--output',required=True,type=Path)
    ap.add_argument('--seeds',default=','.join(map(str,SEEDS)));ap.add_argument('--modes',default=','.join(MODES))
    ap.add_argument('--cases',default='upstream,incomplete,regression,unknown-oracle');ap.add_argument('--budget',type=int,default=36)
    ap.add_argument('--skip-reduction',action='store_true');args=ap.parse_args()
    try:
        seeds = [int(s) for s in args.seeds.split(',')]
    except ValueError:
        ap.error('--seeds requires comma-separated integers')
    modes = args.modes.split(',')
    cases = args.cases.split(',')
    if not set(modes) <= set(MODES + ['seeds', 'adaptive']):
        ap.error('unsupported mode')
    if not set(cases) <= {'upstream', 'incomplete', 'regression', 'unknown-oracle'}:
        ap.error('unknown case')
    if not 0 <= args.budget <= 128:
        ap.error('--budget must be between 0 and 128')
    for name, values in [('seeds', seeds), ('cases', cases), ('modes', modes)]:
        if len(values) != len(set(values)):
            ap.error(f'duplicate entries in --{name}')
    out = args.output.resolve()
    try:
        out.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        ap.error(f'Output already exists: {out}. Choose a new directory.')
    rows, original, reduced = [], {}, set()
    start = time.monotonic()
    for seed in seeds:
      for kind in cases:
        try:
            run_case(args,out,rows,original,reduced,seed,kind)
        except Exception as exc:
            import traceback
            error={'case':kind,'seed':seed,'error_type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()}
            write_json(out/f'{kind}-{seed}-failure.json',error)
            for mode in (['full'] if kind=='unknown-oracle' else modes):
                existing=next((r for r in rows if r['case_variant']==kind and r['seed']==seed and r['mode']==mode),None)
                if existing:
                    existing['postprocessing_error']=str(exc);existing['run_status']='failure'
                    continue
                apath=out/f'{kind}-{seed}'/mode/'analysis.json'
                support=json.loads(apath.read_text())['support_status'] if apath.exists() else 'unverified'
                rows.append({'case_id':'vul4j14-'+kind,'case_variant':kind,'seed':seed,'mode':mode,
                  'candidate_count':0,'label':'synthetic_wrong' if kind in ('incomplete','regression') else 'developer_fix_control' if kind=='upstream' else 'oracle_unavailable',
                  'oracle_reliable':False,'detected':False,'wrong_observations':0,'generation_seconds':0,'execution_seconds':0,'shared_build_seconds':0,
                  'original_suite_patch_passed':False,'path':str(apath.parent),'support_status':support,'execution_succeeded':False,
                  'run_status':'unsupported' if support=='unsupported' else 'failure','error':str(exc)})
            write_json(out/'rows.json',rows)
    write_json(out/'summary.json',summarize(rows))
    with (out/'result.csv').open('w',newline='',encoding='utf-8') as f:
        writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for row in rows for k in row)));writer.writeheader();writer.writerows(rows)
    write_json(out/'run.json',{'command':sys.argv,'seeds':seeds,'modes':modes,'total_wall_seconds':time.monotonic()-start,
         'environment_java_home':os.environ.get('JAVA_HOME'),'a_frozen_v1_unchanged':True,'execution_profile':'isolated_three_version',
         'original_suite':original,'note':'No claim of full-project Vul4J reproduction or universal patch correctness'})
    print('OUTPUT='+str(out),flush=True)

    failed = False
    for row in rows:
        status = row['run_status']
        print(f"{row['case_variant']} / {row['mode']} / {row['seed']}: {status} "
              f"inputs={row['candidate_count']} findings={row['wrong_observations']}", file=sys.stderr)
        if status in ('failure', 'timeout'):
            failed = True
            print(row.get('postprocessing_error') or row.get('error') or row['path'], file=sys.stderr)
    return int(failed)

if __name__ == '__main__':
    sys.exit(main())
