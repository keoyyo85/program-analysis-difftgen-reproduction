"""Changed-condition features for bounded sampling, never an oracle solver."""
from collections import Counter
from .analysis import descendants, identifier, int_literal, text_of, touched, OPS, REVERSE, condition_records, normalize


def extract(method, source, changed_lines, parameter, side):
    nodes=list(descendants(method['body']))
    declarations=[n for n in nodes if n['kind']=='VariableDeclarationFragment']
    counts=Counter(identifier(n.get('name')) for n in declarations)
    writes={identifier(n.get('leftHandSide')) for n in nodes if n['kind']=='Assignment'}
    aliases={parameter:{'measure':'length','parameter':parameter,'support':'supported_direct_parameter'}}
    for d in declarations:
        name=identifier(d.get('name'));init=d.get('initializer') or {}
        if counts[name]!=1 or name in writes:continue
        if identifier(init) in aliases:
            aliases[name]=dict(aliases[identifier(init)],assignment_location=d['span'])
        if init.get('kind')=='MethodInvocation' and identifier(init.get('name'))=='substring' and identifier(init.get('expression'))==parameter:
            args=init.get('arguments',[])
            if len(args)==2 and int_literal(args[0])==2:
                aliases[name]={'measure':'component_length','parameter':parameter,'local':name,
                  'assignment_location':d['span'],'derivation':text_of(source,init),
                  'support':'partial_configured_component_mapping; dynamic substring end not inverted'}
    features=[];unsupported=[]
    # Reuse A v1's actual straight-line alias/assignment analysis in the
    # production path; do not substitute names with text matching.
    for record in condition_records(method,source):
        if not touched(record['_expression'],changed_lines):continue
        associated=normalize(record)
        if associated.get('kind')=='parameter' and associated.get('measure')=='length':
            features.append({'side':side,'kind':'length_comparison','parameter':associated['parameter'],
              'measure':'length','boundary':associated['boundary'],'operator':associated['operator'],
              'condition':record['text'],'location':record['location'],'branch_location':record['statement_location'],
              'directly_controlled_ranges':record['controlled_ranges'],'support':'supported_v1_straight_line_association',
              'association_evidence':associated['evidence']})
    for branch in nodes:
        if branch['kind'] not in ('IfStatement','ConditionalExpression'):continue
        condition=branch.get('expression')
        if not touched(condition,changed_lines):continue
        ranges=({'then':branch['thenExpression']['span'],'else':branch['elseExpression']['span']} if branch['kind']=='ConditionalExpression'
          else {'then':branch['thenStatement']['span'],'else':(branch.get('elseStatement') or {}).get('span')})
        for n in descendants(condition):
            if n['kind']=='MethodInvocation' and identifier(n.get('name')) not in ('length','charAt'):
                unsupported.append({'side':side,'location':n['span'],'expression':text_of(source,n),'reason':'opaque helper; no value or path inference'})
            if n['kind']!='InfixExpression' or n['operator'] not in OPS:continue
            left,right=n['leftOperand'],n['rightOperand'];op=n['operator'];bound=int_literal(right)
            if bound is None and int_literal(left) is not None:
                left,right=right,left;bound=int_literal(right);op=REVERSE[op]
            common={'side':side,'location':n['span'],'branch_location':branch['span'],
              'directly_controlled_ranges':ranges,'condition':text_of(source,n),'operator':op}
            if left.get('kind')=='MethodInvocation' and identifier(left.get('name'))=='length' and not left['arguments'] and bound is not None:
                receiver=identifier(left.get('expression'))
                if receiver in aliases:features.append(dict(common,**aliases[receiver],boundary=bound,kind='length_comparison'))
                else:unsupported.append(dict(common,reason='length receiver association unsupported'))
            if left.get('kind')=='MethodInvocation' and identifier(left.get('name'))=='charAt' and identifier(left.get('expression'))==parameter and len(left['arguments'])==1 and int_literal(left['arguments'][0])==0 and right.get('kind')=='CharacterLiteral':
                raw=right['escapedValue'][1:-1]
                token={'\\\\':'\\','\\n':'\n','\\t':'\t'}.get(raw,raw)
                if len(token)==1:features.append(dict(common,kind='first_character_comparison',parameter=parameter,token=token,support='supported_direct_parameter'))
    unique={}
    for f in features:unique.setdefault((f['location']['start_offset'],f['kind'],f.get('boundary'),f.get('token')),f)
    return {'side':side,'features':list(unique.values()),'unsupported':unsupported}


def priority(value, features):
    """Ranks candidates by syntactic proximity, never by expected outcome."""
    scores=[]
    for f in features:
        if f['kind']=='first_character_comparison':
            scores.append(0 if value.startswith(f['token']) else 2)
        else:
            if f['measure']=='component_length':
                if len(value)<3 or value[0]!=value[1] or value[0] not in '/\\':continue
                end=value.find(value[0],2)
                if end<0:continue
                size=end-2
            else:size=len(value)
            scores.append(abs(size-f['boundary']))
    return min(scores) if scores else 1000000
