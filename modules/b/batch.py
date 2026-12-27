"""Compile once per version; fresh per-arm JVM for explicitly reviewed pure targets.

Reuses the existing runner protocol, value encoder, command capture and oracle.
No compiled directory is shared across versions or independent runs.
"""
import hashlib
import json
import os
from pathlib import Path
import time
from . import executor as e
from .config import sha256_file
from .runner import build_runner_source
from .values import java_expression, parse_canonical, validate_input_preconditions


def runner_source(candidates):
    first=candidates[0]; types=[a['java_type'] for a in first['arguments']]
    source=build_runner_source(first['method']['class_name'],first['method']['name'],types,[] if not types else [a['value'] for a in first['arguments']])
    old='private static final Object[] ARGS = new Object[] { '+', '.join(java_expression(t,a['value']) for t,a in zip(types,first['arguments']))+' };'
    assert old in source
    cases=[]
    for i,c in enumerate(candidates):
        assert c['method']==first['method']
        cases.append('case '+str(i)+': return new Object[]{'+','.join(java_expression(a['java_type'],a['value']) for a in c['arguments'])+'};')
    source=source.replace(old,'private static Object[] ARGS;\nprivate static Object[] input(int i) { switch(i) {'+''.join(cases)+'default: throw new IllegalArgumentException();}}')
    marker='public static void main(String[] ignored) throws Exception {'
    entry='''public static void main(String[] ignored) throws Exception {
        for (String item : ignored) {
            System.out.println("B_CASE_BEGIN=" + item);
            one(Integer.parseInt(item));
            System.out.println("B_CASE_END=" + item);
        }
    }
    private static void one(int index) throws Exception {
        ARGS=input(index);
'''
    return source.replace(marker,entry)


def prepare(cfg,candidates,out):
    for candidate in candidates:validate_input_preconditions(cfg,candidate)
    out=Path(out); out.mkdir(parents=True,exist_ok=False)
    source=runner_source(candidates); states={}
    deps=[d['path'] for d in cfg['_deps']]
    for role in e.ROLES:
        item=cfg['versions'][role]
        if item is None: states[role]=None; continue
        d=out/role; (d/'classes').mkdir(parents=True);(d/'runner').mkdir();(d/'src').mkdir()
        src=d/'src'/item['source_abs'].name; src.write_bytes(item['source_abs'].read_bytes())
        runner=d/'BRunner.java';runner.write_text(source,encoding='utf-8')
        compile=e._run([cfg['java']['javac'],'-encoding','UTF-8','-cp',e._cp(*deps) or '.', '-d',d/'classes',src],d,cfg['timeouts']['compile_s'])
        rc=None
        if compile['exit_code']==0 and not compile['timed_out']:
            rc=e._run([cfg['java']['javac'],'-encoding','UTF-8','-d',d/'runner',runner],d,cfg['timeouts']['compile_s'])
        logs=e._write_logs(d,{'compile':compile,'runner-compile':rc})
        states[role]={'role':role,'dir':d,'source_sha256':sha256_file(src),'source_path':str(src),'compile':compile,'runner_compile':rc,'log_paths':logs}
    return states


def observe(cfg,states,candidate,index,out,recorded_runs=None):
    versions={};out=Path(out);out.mkdir(parents=True,exist_ok=False)
    for role,state in states.items():
        if state is None:
            versions[role]={'role':role,'status':'not_configured','class_loading_verified':False};continue
        d=state['dir'];result={k:v for k,v in state.items() if k!='dir'}
        result.update(status='infrastructure_error',value=None,exception=None,class_loading_verified=False)
        versions[role]=result
        if state['compile']['exit_code'] or state['compile']['timed_out']:
            result['status']='compile_error';continue
        if not state['runner_compile'] or state['runner_compile']['exit_code']:
            result['status']='infrastructure_error';continue
        deps=[v['path'] for v in cfg['_deps']]
        rec=(recorded_runs[role] if recorded_runs is not None else
             e._run([cfg['java']['java'],'-Xmx256m','-Dfile.encoding=UTF-8','-cp',e._cp(d/'classes',d/'runner',*deps),'BRunner',str(index)],d,cfg['timeouts']['run_s']))
        result['run']=rec;result['log_paths']={**result['log_paths'],**e._write_logs(out/role,{'run':rec})}
        if rec['timed_out']: result['status']='timeout';continue
        fields,program=e._parse_lines(rec['stdout']);result['program_stdout']=program
        result['value_type']=fields.get('B_RETURN_TYPE');result['loaded_class_source']=fields.get('B_CLASS_SOURCE')
        result['loaded_class_sha256']=fields.get('B_CLASS_SHA256')
        loaded=e._class_source_path(fields.get('B_CLASS_SOURCE',''))
        expected=(d/'classes'/Path(candidate['method']['class_name'].replace('.','/')+'.class')).resolve()
        if loaded is None or loaded.resolve()!=expected or not expected.is_file():
            result['reason']='target not loaded from exact isolated class path';continue
        actual=sha256_file(expected);result['class_sha256_from_disk']=actual
        if actual!=fields.get('B_CLASS_SHA256') or fields.get('B_PROTOCOL')!='b.runner.v1' or rec['exit_code']:
            result['reason']='class hash/protocol/exit mismatch';continue
        result['class_loading_verified']=True
        try:
            status=fields.get('B_STATUS')
            if status=='return': result.update(status='return',value=parse_canonical(e._decode_b64(fields,'B_VALUE_B64')))
            elif status=='exception': result.update(status='exception',exception={'type':fields.get('B_EXCEPTION_TYPE'),'message':e._decode_b64(fields,'B_EXCEPTION_MESSAGE_B64')})
            else: result['reason']='runner did not return/throw target exception'
        except (ValueError,KeyError): result['reason']='malformed observation'
    return {'case_id':candidate['case_id'],'candidate_id':candidate['candidate_id'],'method':candidate['method'],
            'arguments':candidate['arguments'],'input_values':[a['value'] for a in candidate['arguments']], 'versions':versions}


def observe_many(cfg,states,candidates,indexes,out):
    """One fresh JVM PER VERSION per arm, only for reviewed pure methods.

    Individual return values are framed; time is measured for the whole arm,
    never presented as measured per-input latency. Default observe stays fresh.
    """
    if cfg.get('_deterministic_batch_safe') is not True:
        raise ValueError('batch JVM requires an explicit reviewed deterministic-method declaration')
    out=Path(out);runs={}
    for role,state in states.items():
        if state is None:continue
        d=state['dir'];deps=[v['path'] for v in cfg['_deps']]
        if state['compile']['exit_code'] or not state['runner_compile'] or state['runner_compile']['exit_code']:
            continue
        rec=e._run([cfg['java']['java'],'-Xmx256m','-Dfile.encoding=UTF-8','-cp',e._cp(d/'classes',d/'runner',*deps),
                    'BRunner',*map(str,indexes)],d,cfg['timeouts']['run_s'])
        e._write_logs(out/'batch-logs'/role,{'run':rec})
        frames={};current=None
        for line in rec['stdout'].splitlines(True):
            if line.startswith('B_CASE_BEGIN='):
                current=int(line.strip().split('=',1)[1]);frames[current]=[]
            elif line.startswith('B_CASE_END='):current=None
            elif current is not None:frames[current].append(line)
        runs[role]={i:dict(rec,stdout=''.join(frames.get(i,[])),duration_ms=None,
                          shared_batch_duration_ms=rec['duration_ms'],stdout_is_protocol_frame=True,
                          full_batch_log=str(out/'batch-logs'/role/'logs/run.stdout.log')) for i in indexes}
    results=[]
    for local,i in enumerate(indexes):
        per_role={r:runs[r][i] for r in runs}
        results.append(observe(cfg,states,candidates[i],i,out/str(local),per_role))
    return results
