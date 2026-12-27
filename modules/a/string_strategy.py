"""Opt-in AST + declared-domain string neighbourhood search. No oracle access.

Unlike strict a.request.v1, this uses a.request.string.v2 and reports partial:
the domain grammar is supplied, opaque calls are recorded, never solved.
"""
import hashlib
import itertools
import json
from pathlib import Path
import random
from .analysis import (condition_records, descendants, digest, text_of,
                       touched, verify_diff)
from .ast_bridge import export_ast
from .guidance import extract, priority
from .impact import describe

_AST_CACHE = {}  # per-process content-addressed read-only parses; no oracle input


def analyze(request, request_dir, evidence_dir):
    allowed={'schema_version','case_id','case_kind','before_source','patch_source','diff_path','target_signature','config'}
    if set(request)!=allowed or request['schema_version']!='a.request.string.v2':
        raise ValueError('exact string v2 fields required; no reference/oracle')
    if request['case_kind'] not in ('real','teaching') or not isinstance(request['case_id'],str) or not request['case_id']:
        raise ValueError('invalid case identity')
    if any(not isinstance(request[k],str) or not request[k] for k in ('before_source','patch_source','diff_path','target_signature')):
        raise ValueError('nonempty source paths and target signature required')
    config=request['config']
    if not isinstance(config,dict): raise ValueError('config must be object')
    if set(config)-{'seed','budget','max_length','seed_inputs','separators','alphabet','max_component_length','mode'}:
        raise ValueError('unknown string config; no expected answer allowed')
    seed=config['seed']; limit=config.get('budget',32); maxlen=config.get('max_length',64)
    if type(seed)!=int or type(limit)!=int or type(maxlen)!=int or not 0<=limit<=128 or not 0<=maxlen<=256:
        raise ValueError('invalid seed or bounded budget')
    if config.get('mode','full') not in ('full','seeds','random','no_impact','no_neighbours'):
        raise ValueError('unknown ablation mode')
    alphabet=config.get('alphabet',['a','.','-'])
    separators=config.get('separators',['/','\\'])
    if not isinstance(alphabet,list) or not isinstance(separators,list) or not alphabet or not separators or any(not isinstance(s,str) or len(s)!=1 or ord(s)>127 for s in alphabet+separators):
        raise ValueError('one ASCII character per domain token required')
    width=config.get('max_component_length',2)
    if type(width)!=int or not 0<=width<=3 or len(alphabet)>8: raise ValueError('grammar resource limit')
    paths={k:(Path(request_dir)/request[k]).resolve() for k in ('before_source','patch_source','diff_path')}
    raw={k:p.read_bytes() for k,p in paths.items()}
    source={k:b.decode('utf-8') for k,b in raw.items()}
    old,new,hunks=verify_diff(source['before_source'],source['patch_source'],source['diff_path'])
    asts={}
    adapter=digest((Path(__file__).parent/'java/AstExport.java').read_bytes())
    for k in ('before_source','patch_source'):
        cache_key=(digest(raw[k]),adapter)
        if cache_key not in _AST_CACHE: _AST_CACHE[cache_key]=export_ast(paths[k],Path(evidence_dir)/k)
        asts[k]=_AST_CACHE[cache_key]
    methods={k:next((m for m in a['methods'] if m['signature']==request['target_signature']),None) for k,a in asts.items()}
    def artifact(status,changes,candidates,events,why):
        return dict(schema_version='a.analysis.v1',artifact_kind='candidate_inputs_not_execution_results',
          case_id=request['case_id'],case_kind=request['case_kind'],statistics_eligible=False,
          support_status=status,scope='local AST impact + declared bounded string grammar; no call/path proof',
          sources={k:{'path':str(paths[k]),'sha256':digest(raw[k])} for k in paths},diff_hunks=hunks,
          changes=changes,unhandled_changes=why,candidates=candidates,
          generation=dict(max_candidates=limit,max_length=maxlen,retained=len(candidates),events=events,
            truncated_attempts=sum(e.get('disposition')=='truncated' for e in events),seed=seed,mode=config.get('mode','full'),
            implementation={'version':'a.string.v2.1','sha256':digest(Path(__file__).read_bytes()),'guidance_sha256':digest((Path(__file__).parent/'guidance.py').read_bytes()),'binding_resolution':False}),
          limitations=['domain grammar explicitly configured, not inferred from reference','opaque calls and object state not resolved',
                       'partial candidates require B replay; no reachability guarantee','no global correctness or coverage claim'])
    bm,pm=methods.values()
    if not bm or not pm or not all(m['is_static'] and len(m['parameters'])==1 and m['parameters'][0]['java_type']=='java.lang.String' for m in methods.values()):
        return artifact('unsupported',[],[],[],[{'support_status':'unsupported','reason':'requires unchanged static single-String signature'}])
    if bm['parameters']!=pm['parameters']: raise ValueError('parameter declaration changed')
    if not (touched(bm,old) or touched(pm,new)):
        return artifact('unsupported',[],[],[],[{'support_status':'unsupported','reason':'target method not changed; no interprocedural inference'}])
    param=bm['parameters'][0]['name']; info={k:bm[k] for k in ('class_name','name','signature','parameters','return_type','is_static')}
    # Direct parameter use is evidence of association, not proof of helper semantics.
    uses=[n['span'] for n in descendants(bm['body']) if n['kind']=='SimpleName' and n.get('identifier')==param]
    if not uses: return artifact('unsupported',[],[],[],[{'support_status':'unsupported','reason':'no direct parameter use'}])
    sides={}
    for side,m,lines,key in [('before',bm,old,'before_source'),('after',pm,new,'patch_source')]:
        # Preserve all branch spans of the changed method as syntactic impact candidates.
        records=condition_records(m,source[key])
        inventory=[{k:v for k,v in rec.items() if not k.startswith('_')} for rec in records]
        sides[side]={'text':text_of(source[key],m['body']),'location':m['body']['span'],
          'statement_location':m['body']['span'],'control_kind':'Block','controlled_ranges':{'branch_inventory':inventory},
          'guards':[],'association':{'kind':'domain_configured_parameter','parameter':param,'java_type':'java.lang.String',
          'evidence':['direct String parameter references in changed AST method','no helper value inference']}}
    changes=[{'change_id':'target-method','file':str(paths['before_source']),'method':info,'support_status':'partial',
      'reasons':['changed method scope; individual branch reachability not proven'],
      'analysis_basis':['JDT method-body difference and per-side branch inventory','verified complete diff','declared domain grammar'],
      **sides}]
    # Fine branch/parameter evidence is computed BEFORE input selection.
    impact=describe(request,request_dir,evidence_dir,asts=asts)
    guidance=[extract(bm,source['before_source'],old,param,'before'),extract(pm,source['patch_source'],new,param,'after')]
    features=[f for g in guidance for f in g['features']]
    changes[0]['impact']=impact
    changes[0]['generation_guidance']=guidance
    pool=[]; skipped=[]
    def add(value,rule,detail):
        if not isinstance(value,str): raise ValueError('seed must be string')
        pool.append((value,rule,detail))
    seeds=config.get('seed_inputs',[])
    if not isinstance(seeds,list) or len(seeds)>128: raise ValueError('bounded seed list required')
    for s in seeds: add(s,'allowed_seed',{'source':'explicit normal domain seed'})
    mode=config.get('mode','full'); rng=random.Random(seed)
    neighbour_on=mode in ('full','no_impact')
    impact_on=mode in ('full','no_neighbours')
    if neighbour_on:
        # Domain component lengths 0..width; no stored exploit or expected output.
        hosts=[''.join(x) for n in range(width+1) for x in itertools.product(alphabet,repeat=n)]
        for sep in separators:
            for host in hosts: add(sep*2+host+sep+'a','embedded_component_boundary',{'component_length':len(host),'separator':sep})
        # Both sides' actual modified length comparisons, not every literal.
        for f in features:
            if f['kind']!='length_comparison':continue
            boundary=f['boundary']
            for delta in (-1,0,1):
                length=boundary+delta
                if not 0<=length<=maxlen:
                    skipped.append({'disposition':'skipped','reason':'negative_length' if length<0 else 'length_budget','boundary':boundary,'offset':delta,'source_feature':f})
                    continue
                detail={'boundary':boundary,'offset':delta,'source_feature':f}
                if f['measure']=='component_length':
                    for sep in separators:add(sep*2+'a'*length+sep+'a','changed_component_length_neighbour',detail)
                else:add('a'*length,'changed_parameter_length_neighbour',detail)
    if mode!='seeds':
        # Same RNG background for both independent ablations. The domain
        # sampler remains active when systematic neighbourhood expansion is off.
        domain_rng=random.Random(seed ^ 0xA14)
        for i in range(limit*3):
            sep=domain_rng.choice(separators)
            host=''.join(domain_rng.choice(alphabet) for _ in range(domain_rng.randrange(width+1)))
            add(sep*2+host+sep+'a','seeded_domain_background',{'draw':i,'seed':seed})
        chars=''.join(alphabet+separators)
        for i in range(limit*3):
            add(''.join(rng.choice(chars) for _ in range(rng.randrange(0,min(maxlen,12)+1))),
                'seeded_random_background',{'draw':i,'seed':seed})
    raw_pool_sha=digest(json.dumps(pool,sort_keys=True).encode())
    if impact_on:
        # Keep declared normal seeds as a common prefix; rank all remaining
        # proposals using changed branch/parameter information alone.
        prefix=pool[:len(seeds)]; rest=pool[len(seeds):]
        pool=prefix+sorted(rest,key=lambda item:priority(item[0],features))
    candidates=[]; seen={}; events=list(skipped)
    for value,rule,detail in pool:
        if len(value)>maxlen: events.append({'disposition':'skipped','reason':'length_budget'}); continue
        if value in seen:
            seen[value]['provenance'].append({'change_id':'target-method','side':'both','condition':'changed method AST inventory',
              'parameter':param,'boundary':detail.get('boundary',len(value)),'offset':detail.get('offset',0),
              'rule':rule,'measure':'length','detail':detail}); continue
        if len(candidates)>=limit:
            events.append({'disposition':'truncated','reason':'max_candidates','rule':rule}); continue
        args=[{'name':param,'java_type':'java.lang.String','value':value}]
        item={'candidate_id':request['case_id']+'-'+digest(json.dumps(args,sort_keys=True).encode())[:12],
          'case_id':request['case_id'],'method':info,'arguments':args,
          'provenance':[{'change_id':'target-method','side':'both','condition':'changed method AST inventory','parameter':param,
             'boundary':detail.get('boundary',len(value)),'offset':detail.get('offset',0),'rule':rule,'measure':'length','detail':detail}],
          'validation':{'type_and_config_checked':True,'business_validity':'not_proven','path_feasibility':'not_proven','oracle_used':False}}
        candidates.append(item);seen[value]=item
    result=artifact('partial',changes,candidates,events,[])
    result['generation']['mechanisms']={'impact_guidance':impact_on,'systematic_neighbours':neighbour_on,
      'background_sampler':mode!='seeds','raw_pool_sha256':raw_pool_sha,
      'guidance_features_sha256':digest(json.dumps(features,sort_keys=True).encode()),
      'guidance_features':features,'policy':'stable proximity ranking before dedup/truncation; no oracle feedback'}
    for c in candidates:
        for p in c['provenance']:
            p['detail']['impact_guidance_applied']=impact_on
            p['detail']['guidance_priority']=priority(c['arguments'][0]['value'],features) if impact_on else None
            p['detail']['source_features']=features if impact_on else []
    result['unhandled_changes']=[{'support_status':'unsupported','reason':u['reason'],'location':u['location'],'side':g['side']} for g in guidance for u in g['unsupported']]
    return result
