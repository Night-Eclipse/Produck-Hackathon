"""Train the topic MLP from approved labels only. NumPy is training-only."""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import random

for variable in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'):
    os.environ[variable] = '1'

import numpy as np
import agent

DATA = agent.ROOT/'benchmarks/agent_train.jsonl'


def examples(path):
    if path.stat().st_size > 2_000_000:
        raise ValueError('Dataset too large')
    rows = []
    for line in path.read_text(encoding='utf8').splitlines():
        if line.strip():
            item = json.loads(line)
            if (not isinstance(item,dict) or set(item) != {'query','topic'} or
                item['topic'] not in agent.TOPICS or not isinstance(item['query'],str)
                or not 1 <= len(item['query'].strip()) <= 500):
                raise ValueError('Expected approved short query and topic only')
            rows.append(item)
    return rows


def fit(rows):
    df = Counter()
    for row in rows:
        df.update(agent.features(row['query']).keys())
    vocab = {k:[i,round(min(2.3, 1 + math.log((len(rows)+1)/(df[k]+1))*.25),6)]
             for i,k in enumerate(sorted(df))}
    n = len(rows)
    X = np.zeros((n,len(vocab)))
    Y = np.zeros((n,len(agent.TOPICS)))
    for j,row in enumerate(rows):
        for i,v in agent.vector(row['query'],vocab).items():
            X[j,i] = v
        Y[j,agent.TOPICS.index(row['topic'])] = 1
    rng = np.random.default_rng(472)
    width = 32
    A = rng.normal(0,.12,(X.shape[1],width))
    b = np.full(width,.025)
    B = rng.normal(0,.18,(width,Y.shape[1]))
    c = np.zeros(Y.shape[1])
    weights = [A,b,B,c]
    first = [np.zeros_like(w) for w in weights]
    second = [np.zeros_like(w) for w in weights]
    for step in range(1,81):
        hidden = np.maximum(X @ A + b,0)
        logits = hidden @ B + c
        exp = np.exp(logits-logits.max(axis=1,keepdims=True))
        error = (exp/exp.sum(axis=1,keepdims=True)-Y)/n
        dh = (error @ B.T)*(hidden>0)
        grads = [X.T @ dh + .0002*A, dh.sum(axis=0),
                 hidden.T @ error + .0002*B, error.sum(axis=0)]
        for i,(param,g) in enumerate(zip(weights,grads)):
            first[i] = .9*first[i] + .1*g
            second[i] = .999*second[i] + .001*g*g
            param -= .036*(first[i]/(1-.9**step))/(np.sqrt(second[i]/(1-.999**step))+1e-8)
    return dict(format=1,topics=list(agent.TOPICS),vocabulary=vocab,
                hidden=A.round(7).tolist(),bias=b.round(7).tolist(),
                output=B.T.round(7).tolist(),offset=c.round(7).tolist(),
                samples=n,seed=472,epochs=80)


def validation(rows):
    by_class = [[r for r in rows if r['topic']==t] for t in agent.TOPICS]
    rng = random.Random(17)
    for items in by_class:
        rng.shuffle(items)
    results = []
    for i in range(4):
        train = [r for group in by_class for k,r in enumerate(group) if k%4!=i]
        test = [r for group in by_class for k,r in enumerate(group) if k%4==i]
        weights = fit(train)
        results.append(sum(agent.classify(r['query'], weights)[0]==r['topic'] for r in test))
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--feedback',type=Path,help='Additional human-reviewed query/topic JSONL')
    p.add_argument('--output',type=Path,required=True,help='New candidate path')
    args = p.parse_args()
    rows = examples(DATA)
    if args.feedback:
        rows.extend(examples(args.feedback))
    if len(rows)>1000 or len({r['query'].strip().casefold() for r in rows})!=len(rows):
        p.error('Use at most 1000 distinct examples')
    if args.feedback and args.output.resolve().parent == agent.ROOT:
        p.error('Place private candidates outside the application directory')
    scores = validation(rows)
    weights = fit(rows)
    weights['fold_correct'] = scores
    weights['training_sha256'] = hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
    with args.output.open('x',encoding='utf8') as out:
        json.dump(weights,out,separators=(',',':'),allow_nan=False)
    print(json.dumps(dict(rows=len(rows),features=len(weights['vocabulary']),width=len(weights['bias']),
                          validation_correct=sum(scores),folds=scores)))
if __name__=='__main__':
    main()
