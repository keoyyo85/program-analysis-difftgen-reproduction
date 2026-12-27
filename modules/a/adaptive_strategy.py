"""Bounded source-derived length expansion over the unchanged full strategy.

Only before/patch/diff/config enter generation. No execution or oracle feedback.
The finite declared alphabet is reused; long Cartesian products are avoided.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from .string_strategy import analyze as baseline


def analyze(request, request_dir, evidence_dir):
    req=deepcopy(request)
    if req.get('config',{}).get('mode')!='adaptive':
        raise ValueError('adaptive strategy requires mode=adaptive')
    req['config']['mode']='full'
    result=baseline(req,request_dir,evidence_dir)
    config=request['config'];limit=config.get('budget',32);maxlen=config.get('max_length',64)
    old=result['candidates'];known={json.dumps(c['arguments'],sort_keys=True):c for c in old}
    proposals=[];events=[];lengths=set()
    features=result['generation'].get('mechanisms',{}).get('guidance_features',[])
    for feature in features:
        if feature['kind']!='length_comparison':continue
        component=feature['measure']=='component_length'
        for offset in (-1,0,1):
            length=feature['boundary']+offset
            if length<0 or length+(4 if component else 0)>maxlen:
                events.append({'disposition':'skipped','reason':'adaptive_length_limit','length':length,'source_feature':feature});continue
            lengths.add(length)
            for char in config.get('alphabet',['a','.','-']):
                for sep in config.get('separators',['/','\\']) if component else ['']:
                    value=sep*2+char*length+sep+'a' if component else char*length
                    args=[{'name':feature['parameter'],'java_type':'java.lang.String','value':value}]
                    key=json.dumps(args,sort_keys=True)
                    if key in known:continue
                    item={'candidate_id':request['case_id']+'-'+hashlib.sha256(key.encode()).hexdigest()[:12],
                      'case_id':request['case_id'],'method':deepcopy(old[0]['method']) if old else deepcopy(result['changes'][0]['method']),
                      'arguments':args,'provenance':[{'change_id':'target-method','side':feature['side'],'condition':feature['condition'],
                        'parameter':feature['parameter'],'boundary':feature['boundary'],'offset':offset,
                        'rule':'adaptive_representative_length_expansion','measure':feature['measure'],
                        'detail':{'source_feature':feature,'representative_character':char,'length':length,'semantic_mapping':'partial_declared_context' if component else 'direct_parameter_length'}}],
                      'validation':{'type_and_config_checked':True,'business_validity':'not_proven','path_feasibility':'not_proven','oracle_used':False}}
                    known[key]=item;proposals.append(item)
    # Preserve normal seeds; split the remaining finite budget between the
    # baseline queue and new proposals. With no new values, full is unchanged.
    prefix=[c for c in old if any(p['rule']=='allowed_seed' for p in c['provenance'])]
    tail=[c for c in old if c not in prefix];pool=list(prefix)
    for i in range(max(len(tail),len(proposals))):
        if i<len(tail):pool.append(tail[i])
        if i<len(proposals):pool.append(proposals[i])
    result['candidates']=pool[:limit]
    events.extend({'disposition':'truncated','reason':'adaptive_shared_candidate_budget','candidate_id':c['candidate_id']} for c in pool[limit:])
    generation=result['generation'];generation['mode']='adaptive';generation['retained']=len(result['candidates'])
    generation['events'].extend(events);generation['truncated_attempts']=sum(e.get('disposition')=='truncated' for e in generation['events'])
    generation['implementation']={'version':'a.adaptive.v1','sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'base':generation['implementation']}
    generation['adaptive']={'source_lengths':sorted(lengths),'new_unique_proposals':len(proposals),'candidate_budget':limit,
      'selection':'normal seeds, then baseline/new proposals alternating','oracle_used':False,
      'fallback_reason':None if features else 'no supported changed length feature; retain full strategy'}
    return result
