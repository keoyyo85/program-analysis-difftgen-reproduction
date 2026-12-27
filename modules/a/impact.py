"""Fine syntactic branch detail supplement. Does not read an oracle.

Explicitly represents added ternary guards; an old unconditional return has
condition=null rather than a fabricated pre-patch condition.
"""
from pathlib import Path
from .analysis import descendants, digest, text_of, touched, verify_diff
from .ast_bridge import export_ast


def describe(request,request_dir,evidence_dir,asts=None):
    roles=('before_source','patch_source','diff_path')
    if set(request)-{'schema_version','case_id','case_kind',*roles,'target_signature','config'}:
        raise ValueError('unknown request field; reference/oracle forbidden')
    paths={k:(Path(request_dir)/request[k]).resolve() for k in roles}
    raw={k:p.read_bytes() for k,p in paths.items()};source={k:b.decode('utf-8') for k,b in raw.items()}
    old,new,_=verify_diff(source['before_source'],source['patch_source'],source['diff_path'])
    output={'schema_version':'a.impact.v1','case_id':request['case_id'],'scope':'nodes overlapping changed lines including ancestors; helper semantics unsupported',
            'sources':{k:{'path':str(paths[k]),'sha256':digest(raw[k])} for k in roles},'sides':{}}
    for side,key,lines in [('before','before_source',old),('after','patch_source',new)]:
        ast=asts[key] if asts is not None else export_ast(paths[key],Path(evidence_dir)/key)
        method=next(m for m in ast['methods'] if m['signature']==request['target_signature'])
        nodes=[]
        for n in descendants(method['body']):
            if n['kind'] not in ('ReturnStatement','IfStatement','ConditionalExpression') or not touched(n,lines):continue
            # The enclosing return is retained too, with its own honest kind.
            condition=n.get('expression') if n['kind'] in ('IfStatement','ConditionalExpression') else None
            branches=({'then':n['thenExpression']['span'],'else':n['elseExpression']['span']} if n['kind']=='ConditionalExpression' else
                      {'then':n['thenStatement']['span'],'else':n['elseStatement']['span'] if n.get('elseStatement') else None} if n['kind']=='IfStatement' else {})
            nodes.append({'kind':n['kind'],'location':n['span'],'text':text_of(source[key],n),
              'condition':text_of(source[key],condition) if condition else None,
              'condition_location':condition['span'] if condition else None,'directly_controlled_ranges':branches,
              'semantic_support':'unsupported_opaque_helper' if condition else 'not_a_condition'})
        aliases=[]
        for n in descendants(method['body']):
            if n['kind']!='VariableDeclarationFragment':continue
            init=n.get('initializer') or {}
            if init.get('kind')=='MethodInvocation' and init.get('name',{}).get('identifier')=='substring':
                receiver=init.get('expression') or {}
                if receiver.get('kind')=='SimpleName' and receiver['identifier'] in {p['name'] for p in method['parameters']}:
                    aliases.append({'local':n['name']['identifier'],'parameter':receiver['identifier'],'operation':'substring',
                      'arguments':[text_of(source[key],a) for a in init['arguments']],
                      'location':n['span'],'support':'partial; dynamic end not inverted'})
        output['sides'][side]={'method':method['signature'],'changed_nodes':nodes,'parameter_derivations':aliases}
    return output
