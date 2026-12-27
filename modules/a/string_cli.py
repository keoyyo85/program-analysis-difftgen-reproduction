"""Separate opt-in entry point; the frozen A v1 CLI is unchanged."""
import argparse
import json
from pathlib import Path
import subprocess
from .string_strategy import analyze

def main():
    p=argparse.ArgumentParser();p.add_argument('--request',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=False)
    try:
        request=json.loads(args.request.read_text(encoding='utf-8'))
        if not isinstance(request,dict) or not isinstance(request.get('config'),dict) or 'seed' not in request['config']:
            raise ValueError('string request object with config.seed required')
        if request['config'].get('mode')=='adaptive':
            from .adaptive_strategy import analyze as selected
        else:selected=analyze
        data=selected(request,args.request.resolve().parent,args.output/'parser')
        (args.output/'analysis.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        print(data['case_id'],data['support_status'],len(data['candidates']))
        return 0
    except (ValueError,OSError,subprocess.TimeoutExpired) as e:
        (args.output/'error.json').write_text(json.dumps({'schema_version':'a.error.v1','status':'error','reason':str(e),'statistics_eligible':False}),encoding='utf-8')
        return 2

if __name__=='__main__':raise SystemExit(main())
