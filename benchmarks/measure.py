import time,sys,os,json,subprocess,datetime,traceback
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
clock=time.perf_counter
now=lambda:datetime.datetime.now().astimezone().isoformat()
def save(p,x):
 q=p.with_suffix('.tmp');q.write_text(json.dumps(x,ensure_ascii=False,default=str),encoding='utf8');q.replace(p)
def worker(d,k,m,s,t,long):
 from modules.c.evaluate import request_for,analyze,validate_a,cfg_for,check_source_hashes,batch,oracle,WRONG,ROOT
 import itertools
 req=request_for(k,s,'full' if m=='front' else m,36)
 save(d/'request.json',req);start=clock()
 a=validate_a(analyze(req,ROOT,d/'parser'))
 save(d/'analysis.json',a)
 cs=a['candidates']
 if not cs:save(d/'status.json',dict(status='unsupported'));return
 if m=='front':
  n=len(req['config']['seed_inputs'])
  cs=[v for pair in itertools.zip_longest(cs[n:],cs[:n]) for v in pair if v]
 save(d/'order.json',[x['candidate_id'] for x in cs])
 b=clock();cfg=cfg_for(k,d/'analysis.json',d/'config.json');check_source_hashes(cfg,a)
 cfg['_deterministic_batch_safe']=True
 st=batch.prepare(cfg,cs,d/'build');u=clock()
 hit=None;rows=[]
 def record(i,ex):
  nonlocal hit
  o=oracle.evaluate(cfg,ex);v=ex['versions']
  r=dict(index=i+1,input=cs[i]['arguments'][0]['value'],oracle=o,versions={k:{p:a.get(p) for p in ('status','value','class_loading_verified','class_sha256_from_disk')} for k,a in v.items()},elapsed=clock()-t,search=clock()-u)
  if o['classification'] in WRONG and hit is None:hit=r
  rows.append(r)
  with open(d/'events.jsonl','a',encoding='utf8') as f:print(json.dumps(r),file=f)
 for i,c in enumerate(cs):
  record(i,batch.observe(cfg,st,c,i,d/f'v{i}'))
  if hit:
   if not long and i+1<len(cs):
    for j,e in enumerate(batch.observe_many(cfg,st,cs,list(range(i+1,len(cs))),d/'tail'),i+1):record(j,e)
   break
 status='ok' if all(r['oracle']['status']=='evaluated' for r in rows) else 'unknown'
 save(d/'status.json',dict(status=status,hit=hit,total=len(rows),useful=sum(r['oracle']['classification'] in WRONG for r in rows),generation=b-start,build=u-b,execution=clock()-u))
def run():
 import psutil,random
 base=Path(sys.argv[1]).resolve();base.mkdir(parents=True,exist_ok=True)
 long=False
 spent=sum(json.loads(p.read_text())['wall'] for p in base.glob('*/meta.json'))
 end=float('inf')
 for n in range(3):
  seed=(25141)+n
  modes=['random','full','front','no_impact','no_neighbours']
  for k in ['regression','incomplete','upstream']:
   for m in modes[n%5:]+modes[:n%5]:
    if end<=clock():return
    d=base/f'{seed}-{k}-{m}'
    if (d/'meta.json').exists():continue
    if d.exists():d.rename(base.parent/(d.name+'-interrupted-'+str(time.time_ns())))
    d.mkdir();t=clock();start=now()
    cmd=[sys.executable,str(Path(__file__).resolve()),'worker',str(d),k,m,str(seed),str(t),str(int(long))]
    print(start,d.name,flush=True);cpu={};peak=0;timeout=False
    with open(d/'stdout.log','w') as out,open(d/'stderr.log','w') as err:
     p=subprocess.Popen(cmd,stdout=out,stderr=err)
     while p.poll() is None:
      try:
       root=psutil.Process(p.pid);procs=root.children(recursive=True)+[root];mem=0
       if clock()>min(end,t+90):
        timeout=True
        for q in procs:
         try:q.kill()
         except psutil.Error:pass
        break
       for q in procs:
        mem+=q.memory_info().rss;cpu[q.pid]=sum(q.cpu_times()[:2])
       peak=max(peak,mem)
      except psutil.Error:pass
      time.sleep(.15)
     p.wait()
    save(d/'meta.json',dict(start=start,end=now(),wall=clock()-t,exit=p.returncode,timeout=timeout,peakRSS=peak,cpu=cpu,command=cmd,seed=seed,kind=k,mode=m))
    if p.returncode and not timeout:print((d/'stderr.log').read_text(errors='replace')[-500:],flush=True)
    if p.returncode and not timeout and not list(base.glob('*/status.json')):return
    if '--one' in sys.argv:return
if __name__=='__main__':
 if sys.argv[1]=='worker':worker(Path(sys.argv[2]),*sys.argv[3:5],int(sys.argv[5]),float(sys.argv[6]),int(sys.argv[7]))
 else:run()

