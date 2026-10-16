import json,re
from app.eval import evaluate_case
from app.models import Entities
d=json.load(open('/srv/evals/results/baseline_v6.json'))
def toks(n): return [t[:5] for t in re.split(r"[\W_]+", re.sub(r"\s*\(.*?\)","",n).lower()) if len(t)>2]
def run(case, window):
    exp=json.load(open(f'/srv/evals/cases/{case}/expected.json'))
    text=open(f'/srv/evals/cases/{case}/research.md',encoding='utf-8').read()
    paras=[p.lower() for p in re.split(r"\n\s*\n|\n(?=[-*\d|])",text) if p.strip()]
    present=lambda n,p: bool(toks(n)) and all(x in p for x in toks(n))
    rs=[];ps=[];b=[];bp=[]
    for r in next(x for x in d['results'] if x['case']==case)['runs']:
        e=Entities.model_validate(r['entities'])
        s0=evaluate_case(e,exp,research_text=text)['relations']
        keep=[]
        for rel in e.relations:
            for i in range(len(paras)):
                blob=" ".join(paras[max(0,i-window):i+1+window])
                if present(rel.source,blob) and present(rel.target,blob): keep.append(rel); break
        e.relations=keep
        s1=evaluate_case(e,exp,research_text=text)['relations']
        b.append(s0['recall']);bp.append(s0['precision']);rs.append(s1['recall']);ps.append(s1['precision'])
    m=lambda x:round(sum(x)/len(x),2)
    print(f"{case} window={window}: R {m(b)}->{m(rs)}  P {m(bp)}->{m(ps)}")
for case in ('long_document','long_logistics'):
    for w in (0,1):
        run(case,w)
