import json,re
from app.eval import name_matches_expected_endpoint
from app.models import Entities
d=json.load(open('/srv/evals/results/baseline_v6.json'))
def toks(n): return [t[:5] for t in re.split(r"[\W_]+", re.sub(r"\s*\(.*?\)","",n).lower()) if len(t)>2]
for case in ('long_document','long_logistics'):
    exp=json.load(open(f'/srv/evals/cases/{case}/expected.json'))
    text=open(f'/srv/evals/cases/{case}/research.md',encoding='utf-8').read().lower()
    paras=[p for p in re.split(r"\n\s*\n|\n(?=[-*\d|])",text) if p.strip()]
    def present(n,p):
        t=toks(n); return bool(t) and all(x in p for x in t)
    tot=g=rev=0; ungrounded=[]
    for run in next(r for r in d['results'] if r['case']==case)['runs']:
        e=Entities.model_validate(run['entities'])
        pairs={(r.source,r.target) for r in e.relations}
        for r in e.relations:
            if any(name_matches_expected_endpoint(r.source,x['source'],exp) and name_matches_expected_endpoint(r.target,x['target'],exp) for x in exp['relations']): continue
            tot+=1
            if any(present(r.source,p) and present(r.target,p) for p in paras): g+=1
            else: ungrounded.append(f"{r.source} -> {r.target}")
            if (r.target,r.source) in pairs: rev+=1
    print(case,'unmatched relations over 3 runs:',tot,'| both endpoints in one paragraph (proxy):',g,'| reversed pair also present:',rev)
    print('  ungrounded examples:',sorted(set(ungrounded))[:6])
