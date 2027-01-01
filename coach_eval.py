"""Controlled learning check on synthetic team shorthand, separate from the holdout."""
import json
from pathlib import Path
import agent
import server

# The phrases deliberately carry no ordinary subscription meaning.
LESSONS = [
    ('blue ledger line','price','Membership costs $13 per month.'),
    ('green calendar strip','term','The minimum term is six months.'),
    ('open door workflow','cancel','Customers may cancel in settings.'),
    ('orange return envelope','refund','Refunds are available for 15 days.'),
    ('silver invoice margin','fees','An extra fee applies for delivery.'),
    ('white calendar circle','renewal','The plan renews each month.'),
    ('purple appendix flag','exceptions','The fee is waived for students.'),
]


def simulate():
    coach = agent.Coaches()
    owner = ('example','session')
    checks = []
    def submit(query, doc, actor=owner):
        d,_=server.run_search(server.validate_request(dict(query=query,mode='local',documents=[doc])))
        if d['usage']['calls'] != 0:
            raise ValueError('Unexpected call')
        return d['request_id'],coach.suggest(actor,d)
    for phrase,topic,doc in LESSONS:
        q='Review the '+phrase
        rid,before=submit(q,doc)
        correction=coach.teach(owner,dict(request_id=rid,topic=topic))
        _,exact=submit(q,doc)
        _,similar=submit('Please '+q,doc)
        _,other=submit(q,doc,('other','session'))
        _,missing=submit(q,'The support portal opens on weekdays.')
        checks.append(dict(phrase=phrase,topic=topic,before=before['topic'],correction=correction['topic']==topic,
            repeat=exact['topic']==topic and exact['source']=='feedback',
            neighbor=similar['topic']==topic and similar['source']=='feedback',
            isolated=other['topic']==before['topic'] and other['source']!='feedback',
            withheld=missing['action']=='request' and 'evidence_id' not in missing))
    coach.teach(owner,dict(request_id=rid,topic='reset'))
    cleared=all(submit('Review the '+p,d)[1]['source']!='feedback' for p,t,d in LESSONS)
    passed=cleared and all(all(r[field] for field in ('correction','repeat','neighbor','isolated','withheld')) for r in checks)
    return dict(scope='Controlled correction of seven invented labels. Near variants add one word. No model retraining.',
                passed=passed,cleared=cleared,rows=checks)


def policy():
    import policy_eval
    import showcase_eval
    reports = {s:policy_eval.evaluate(s+'.jsonl') for s in ('policy-review','challenge','final-blind','sealed','fresh')}
    for name,options in [('showcase',{}),('studio',dict(studio=True)),('studio_fresh',dict(fresh=True))]:
        reports[name]=showcase_eval.evaluate(showcase_eval.ROOT,**options)
    rows=[row for report in reports.values() for row in report['rows']]
    return dict(scope='Eight existing visible synthetic sets, regression only.',count=len(rows),
                correct=sum(r['observed']==r['expected'] for r in rows),
                missed_states=[r['id'] for r in rows if r['observed']!=r['expected']],
                excerpts=sum(r['required'] for r in rows),missed=sum(len(r['missed']) for r in rows),
                findings=sum(r['findings'] for r in rows),exact=sum(r['exact'] for r in rows))


if __name__=='__main__':
    r=simulate()
    print(json.dumps(dict(adaptation=r,policy=policy()),indent=2))
    raise SystemExit(0 if r['passed'] else 1)
