import json,sys
from app.eval import match_name, name_matches_expected_endpoint
from app.models import Entities
d=json.load(open('/srv/evals/results/baseline_v6.json'))
exp=json.load(open('/srv/evals/cases/long_document/expected.json'))
for i,run in enumerate(next(r for r in d['results'] if r['case']=='long_document')['runs']):
    e=Entities.model_validate(run['entities'])
    print('--- run',i)
    print('missed containers:',[x['name'] for x in exp['containers'] if not any(match_name(c.name,x) for c in e.deployment.containers)])
    print('extracted:',[(c.name,c.component) for c in e.deployment.containers])
    print('unmatched extracted containers:',[c.name for c in e.deployment.containers if not any(match_name(c.name,x) for x in exp['containers'])])
print('expected containers:',[(x['name'],x.get('aliases')) for x in exp['containers']])
