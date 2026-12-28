"""只读汇总两个已结束的固定批次和已落盘的采样计划，不枚举正在合成的任务。"""
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

OUT = Path(__file__).resolve().parents[1]
REPO = OUT.parents[1] / "ctf_foundry"
BATCHES = ['run-env-v1-20261226-four-role-forensics-glm-156',
           'run-env-v1-20261226-four-role-misc-167']
PILOT = 'run-sft-20261228-pilot30'
digests = {}


def read(rel):
    raw = (REPO / rel).read_bytes()
    digests[str(rel)] = sha256(raw).hexdigest()
    return json.loads(raw)


def stats(rows):
    accepted = [row for row in rows if row["status"] == "passed"]
    assert all(row['status'] in ('passed','failed') for row in rows)
    ev = [row.get("evolution", {}) for row in rows]
    decisions = sum((Counter(r.get("decisions", {})) for r in ev), Counter())
    assert sum(decisions.values()) == sum(r.get('candidates',0) for r in ev)
    frozen_ev = [r["evolution"] for r in accepted]
    assert all(r['stop'] in ('accepted', 'limit') for r in frozen_ev)
    assert all(0 <= r['selected_round'] <= r['rounds'] <= 3 for r in frozen_ev)
    return dict(
        total=len(rows),reviewed=sum(r.get('candidates', 0) > 0 for r in ev),
        ever_evolve=sum(r.get('decisions',{}).get('evolve',0)>0 for r in ev),
        decisions=dict(decisions),rechecks=sum(r.get('rechecks',0) for r in ev),
        frozen=len(accepted),reason=dict(Counter(r["stop"] for r in frozen_ev)),
        limit_choices=[dict(last=r["rounds"], selected=r["selected_round"])
                       for r in frozen_ev if r["stop"]=="limit"],
        last_round=[sum(r['rounds']==n for r in frozen_ev) for n in range(4)],
        selected_round=[sum(r['selected_round']==n for r in frozen_ev) for n in range(4)],
        blind=dict(Counter(x['blind']['status'] for x in accepted)))


summary = {}
by_id = {}
for name in BATCHES:
    folder = Path('synth') / name
    plan, results = (read(folder/f) for f in ['plan.json','results.json'])
    assert (plan['verifier'],plan['max_evolutions'],plan['blind_steps']) == ('stdio-v2',3,20)
    assert len(plan['jobs']) == 167 and {t['id'] for t in plan['jobs']} == results.keys()
    assert not by_id.keys() & results.keys()
    assert all(r['category'] == plan['categories'][0] for r in results.values())
    by_id.update(results)
    summary[plan['categories'][0]] = stats(list(results.values()))
summary['total'] = stats(list(by_id.values()))
p = read(Path("sft") / PILOT / 'plan.json')
summary['sft_plan'] = dict(created_at=p['created_at'],pool_size=p['pool_size'],
    tasks=len(p['tasks']), attempts_k=p['attempts_k'], counts=Counter(r['category'] for r in p['tasks']),
    source_blind_status=Counter(r['blind_status'] for r in p['tasks']))
summary['inputs_sha256'] = digests
(OUT/'data').mkdir(exist_ok=True)
(OUT/'data/summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
print(json.dumps(summary['total']))
