"""Subscription intent MLP, session adaptation and evidence-gated next actions.

The topic model never produces a statement of fact or makes network requests.
"""
from collections import Counter, OrderedDict
from functools import lru_cache
from pathlib import Path
import json
import math
import re
import threading
import time

import engine
import research

ROOT = Path(__file__).resolve().parent
WEIGHTS = ROOT / 'agent_weights.json'
TOPICS = ('price','term','cancel','refund','fees','renewal','exceptions')
QUESTIONS = {
    'price': 'What is the full recurring rate after any introductory period?',
    'term': 'What is the minimum required commitment in months?',
    'cancel': 'How can a customer cancel and when does cancellation take effect?',
    'refund': 'Are unused payments refundable and what is the deadline?',
    'fees': 'Which extra fees and early termination penalties apply?',
    'renewal': 'Does the plan renew automatically and how much notice is required?',
    'exceptions': 'Which eligibility exceptions or waivers apply to this plan?',
}
STOP = set('the this that my i we our you is are me us an a how what who can does do will it there to for any at on of in if and or be would am have has with when where these they plan subscription service account membership pro'.split())
# The same normalization is applied to training, feedback and evaluation.
ALIASES = {
    'price':r'prices?|rates?|(?:monthly|annual|yearly|recurring) (?:amount|charge|bill|spend|outlay)|how much|costs?|per month|per year|monthly payment|per seat|billed annually',
    'term':r'minimum (?:term|duration|length|stay|period)|commit\w*|lock(?:ed)?[ -]in|how long|contract length|binding|tied (?:in|to|down)|minimum|duration|(?:fixed|set|specified|required) (?:term|period|length)|bound to|binding period|contract|how many months|full year|shortest|month.to.month|obligat\w*',
    'cancel':r'cancel\w*|terminat\w*|quit|opt out|close|discontinue|unsubscribe|end (?:a|my|our|this|the)\b|withdraw|rescind|stop|exit|bail|get out|drop|switch(?:ed)? off|shut (?:it )?down|turn off|ending|stop (?:paying|the plan|my membership|the service|my plan)|leave|end (?:my|the|this) (?:plan|subscription|membership|service)',
    'refund':r'refund\w*|reimburs\w*|money[- ]back|repaid|repay\w*|reverse\w*|returned|recover the cash|payment back|credited back|pay me back|(?:cash|payment|funds?) back|unused (?:time|days|portion)|return (?:my|the) (?:money|payment)|credit(?:ed)?',
    'fees':r'fees?|penalt\w*|surcharge\w*|extra costs?|additional charges?|hidden (?:costs?|charges?|add[- ]ons?)|other charges?|pay extra|tacked|dinged|added on|charges? beyond|above the|fine|paying late|(?:processing|admin\w*|reactivation|transaction|enrollment|activation|late) charges?|(?:early|exit|termination|cancellation|setup) (?:cost|charge)|add[ -]on',
    'renewal':r'renew\w*|roll(?:s|ing)?[ -]over|automatic\w*|next (?:cycle|term)|notice|warning|remind\w*|warn|roll into|notify|continu\w*|keep going|extend(?:s)? itself|expires|auto[ -]extend\w*',
    'exceptions':r'except\w*|waiv\w*|exempt\w*|carve[ -]?out\w*|special (?:cases?|break|treatment|circumstances)|not apply|treated differently|set aside|relax\w*|normal rule|usual rule|exclud\w*|qualif\w*|eligib\w*|hardship',
}
CONCEPT = {k:re.compile(r'\b(?:'+v+r')\b', re.I) for k,v in ALIASES.items()}


def features(query):
    query = query.casefold().replace('’', "'")
    words = [w for w in re.findall('[a-z]{2,}', query) if w not in STOP]
    bag = {w: 1.0 for w in words}
    for word in words:
        padded = '^'+word+'$'
        for i in range(len(padded)-2):
            bag['#'+padded[i:i+3]] = 0.24
    for topic, pattern in CONCEPT.items():
        if pattern.search(query):
            bag['@'+topic] = 3.0
    return bag


def vector(query, vocabulary):
    x = {vocabulary[k][0]: v*vocabulary[k][1] for k,v in features(query).items() if k in vocabulary}
    norm = math.sqrt(sum(v*v for v in x.values())) or 1
    return {i:v/norm for i,v in x.items()}


@lru_cache(maxsize=1)
def model():
    obj = json.loads(WEIGHTS.read_text(encoding='utf8'))
    if obj['topics'] != list(TOPICS) or obj['format'] != 1:
        raise ValueError('Incompatible intent model')
    return obj


def classify(query, weights=None):
    w = weights if weights is not None else model()
    x = vector(query, w['vocabulary'])
    z = w['bias'][:]
    for i,v in x.items():
        for j,a in enumerate(w['hidden'][i]):
            z[j] += v*a
    h = [max(0,t) for t in z]
    logits = [b + sum(v*a for v,a in zip(h,row)) for row,b in zip(w['output'],w['offset'])]
    probs = [math.exp(t-max(logits)) for t in logits]
    best = max(range(len(probs)), key=probs.__getitem__)
    return TOPICS[best], probs[best]/sum(probs), x


def memory_key(query):
    # Hash words locally, retaining context even for an out-of-vocabulary term.
    return frozenset(engine._hash(word) for word in re.findall(r'\w+',query.casefold()) if word not in STOP)


def adapt(key, memory):
    """Bounded, nonparametric user model. Abstain on ambiguous neighbors."""
    if not key:
        return None
    scores = Counter()
    for example,topic in memory.items():
        if example == key:
            return topic
        if len(key & example) >= 3:
            scores[topic] = max(scores[topic], len(key & example)/len(key | example))
    ranked = scores.most_common(2)
    if ranked and ranked[0][1] >= .72 and (len(ranked)==1 or ranked[0][1]-ranked[1][1] >= .15):
        return ranked[0][0]
    return None


# Topic hints select passages for inspection. They do not establish support.
MATCH = {
    'price': r'(?:[$£€¥]|USD\s*)\s*\d+(?:[.,]\d+)?\s*(?:/|per |each |a )?(?:mo(?:nth)?|year|month(?:ly)?|annually)\b|(?:price|priced|monthly|annual|yearly|rate|costs?|per year|per month|each month|per seat)\b.{0,45}[$£€¥]\s*\d|\bfree of charge\b',
    'term': r'\b(?:at least \d+ months?|(?:initial|minimum|required) (?:subscription |contract |billing |membership )?(?:period|term|length)|agree to (?:keep|stay|remain)|(?:day|month|year) minimum|mandatory (?:stay|duration)|(?:one|two|three|six|twelve)[ -]month plan|binds?|full (?:year|term)|fixed term|minimum (?:duration|term|period|stay)|commit\w*|lock(?:ed)?[ -]in|binding|month.to.month|no contract|contract length|(?:\d+|six|twelve)[- ](?:month|year)s? (?:term|contract|agreement)|required to (?:stay|remain))\b',
    'cancel': r'\b(?:stop (?:renewal|subscription)|end (?:plan|membership)|withdraw|cancel\w*|terminat\w*|opt out|unsubscribe|discontinue|close (?:your|the) account|end (?:your|the) (?:plan|service|membership|subscription))\b',
    'refund': r'\b(?:refund\w*|non[- ]?refundable|money back|reimburs\w*|credit(?:ed|s)?|return (?:the|your) (?:money|payment))\b',
    'fees': r'\b(?:fees?|penalt\w*|surcharges?|additional charges?|extra charges?|(?:each|per) additional (?:team )?(?:seat|member|user|license)|(?:setup|activation|termination|exit|cancellation|late) charges?|remaining monthly charges)\b',
    'renewal': r'\b(?:renew\w*|auto[- ]?renew\w*|renewal notice|rolls? over|extend\w* automatically|automatic extension)\b',
    'exceptions': r'\b(?:except\w*|waiv\w*|exempt\w*|without (?:the )?(?:normal|usual|required)|unless|carve[- ]?out|special cases?|only if|provided that)\b'
}
MATCH = {k:re.compile(v,re.I) for k,v in MATCH.items()}


def candidates(data):
    hits = {}
    for item in data['evidence']:
        if (item.get('integrity') != 'verified' or item.get('span_clipped') or
                item.get('role') == 'discovery' or item.get('truncated')):
            continue
        for start,end,_,_ in engine._blocks(item['passage']):
            text = item['passage'][start:end]
            if engine._HOSTILE.search(text) or (research._UNKNOWN.search(text) and
                    not re.search(r'(?i)\b(?:if|when|where) (?:the )?service is unavailable\b', text)):
                continue
            for topic, pattern in MATCH.items():
                if topic == 'cancel' and (research._operator_action(text) or
                        re.search(r'(?i)(?:cancellation|termination) (?:fee|penalty|charge)',text)
                        and not re.search(r'(?i)(?:can|may|must) cancel',text)):
                    continue
                if topic == 'fees' and not pattern.search(re.sub(r'(?i)(?:monthly|annual|subscription|membership) fees?', '', text)):
                    continue
                if pattern.search(text):
                    hits.setdefault(topic,(item['id'],item['start']+start,item['start']+end))
    return hits


def context(data):
    topic, score, x = classify(data['query'])
    known = any(k in model()['vocabulary'] for k in features(data['query']) if not k.startswith('#'))
    if not x or not known or score < .45 or not (
            any(p.search(data['query']) for p in CONCEPT.values()) or
            re.search(r'(?i)\b(?:bill\w*|charg\w*|month\w*|subscription|annual\w*|term\w*|membership|exit|waiv\w*|money|payout|sign[- ]?up|payment\w*)\b',data['query'])):
        topic = None
    state = data['review']['state']
    gate = None
    if data['status']=='failed' or data.get('response_truncated'):
        gate = 'retry'
    elif state=='conflict':
        gate = 'compare'
    elif data.get('mode')=='live' and not any(e.get('role')=='primary' for e in data['evidence']):
        gate = 'request'
    return dict(topic=topic, key=memory_key(data['query']), hits=candidates(data), gate=gate)


def decide(ctx, memory=None):
    memory = memory or {}
    learned = adapt(ctx['key'],memory)
    topic = learned or ctx['topic']
    hit = ctx['hits'].get(topic)
    action = ctx['gate'] or ('clarify' if not topic else 'inspect' if hit else 'request')
    result = dict(topic=topic,action=action,source='feedback' if learned else 'mlp' if topic else 'abstain',
                  lessons=len(memory))
    if action=='inspect':
        result.update(evidence_id=hit[0],start=hit[1],end=hit[2])
    elif action=='request' and topic:
        result['question'] = QUESTIONS[topic]
    return result


class Coaches:
    """Session-local examples and bounded contexts. No raw question or passage history."""
    def __init__(self):
        self.lock = threading.Lock()
        self.users = OrderedDict()

    def purge(self):
        now = time.monotonic()
        for k in list(self.users):
            if now-self.users[k][0]>=1800:
                del self.users[k]

    def suggest(self, owner, data):
        ctx = context(data)
        with self.lock:
            self.purge()
            _,memory,recent = self.users.pop(owner,(0,OrderedDict(),OrderedDict()))
            recent[data['request_id']] = ctx
            while len(recent)>8:
                recent.popitem(last=False)
            self.users[owner] = (time.monotonic(),memory,recent)
            while len(self.users)>32:
                self.users.popitem(last=False)
            return decide(ctx,memory)

    def teach(self, owner, body):
        if (not isinstance(body,dict) or set(body)!={'request_id','topic'} or
                not isinstance(body['request_id'], str) or body['topic'] not in (*TOPICS, 'reset')):
            raise ValueError('Choose a supported topic or reset')
        with self.lock:
            self.purge()
            entry = self.users.get(owner)
            if not entry or body['request_id'] not in entry[2]:
                raise ValueError('Review expired. Run a new review first.')
            _,memory,recent = entry
            ctx = recent[body['request_id']]
            if body['topic']=='reset':
                memory.clear()
            else:
                if not ctx['key']:
                    raise ValueError('Use a more specific question first.')
                memory.pop(ctx['key'],None)
                memory[ctx['key']] = body['topic']
                while len(memory)>32:
                    memory.popitem(last=False)
            return decide(ctx,memory)
