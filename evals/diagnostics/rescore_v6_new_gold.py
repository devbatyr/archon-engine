"""Re-score the long_logistics outputs of baseline_v6.json against the expected.json of review 5.3a (22 relations).

Separates the effect of the new markup (5.3a) from the effect of the relation filter (5.3b) in baseline_v7_long.json.
"""
import json
from app.eval import evaluate_case
from app.models import Entities

d = json.load(open("/srv/evals/results/baseline_v6.json"))
exp = json.load(open("/srv/evals/cases/long_logistics/expected.json"))
text = open("/srv/evals/cases/long_logistics/research.md", encoding="utf-8").read()
runs = next(r for r in d["results"] if r["case"] == "long_logistics")["runs"]
sc = [evaluate_case(Entities.model_validate(r["entities"]), exp, research_text=text)["relations"] for r in runs]
print("long_logistics v6 outputs, new markup: relations R %.2f P %.2f (runs: %s)" % (
    sum(s["recall"] for s in sc) / 3, sum(s["precision"] for s in sc) / 3, [(round(s["recall"], 2), round(s["precision"], 2)) for s in sc]))
