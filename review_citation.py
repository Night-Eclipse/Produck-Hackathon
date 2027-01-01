"""Check an exported evidence packet and attach an explicit human judgment."""
import argparse
import datetime
import json
from pathlib import Path
from engine import check_citation
from server import strict_object, reject_constant

LABELS = ('supported', 'contradicted', 'insufficient')


def assess(packet, claim, judgment, rationale, quote=None):
    if not isinstance(packet, dict) or not isinstance(packet.get('evidence'), dict):
        raise ValueError('Expected the evidence inspector JSON download.')
    item = packet['evidence']
    if judgment not in LABELS or not all(isinstance(s,str) and 0<len(s.strip())<=2000 for s in (claim,rationale)):
        raise ValueError('Provide a decision, claim and reason of up to 2000 characters.')
    quote = item.get('passage') if quote is None else quote
    if not isinstance(quote,str) or not quote.strip():
        raise ValueError('A quotation is required.')
    check = check_citation(item,packet.get('snapshot'),dict(evidence_id=item.get('id'),quote=quote))
    if check['integrity']!='verified' or check['quotation']!='exact':
        raise ValueError('Snapshot integrity or quotation check failed.')
    record = {key:item[key] for key in ('id','url','snapshot_digest','start','end','offset_unit','passage')}
    record.update(untrusted=True,quote=quote)
    return dict(citation=record,automated=check,human_review=dict(
        claim=claim.strip(),decision=judgment,reason=rationale.strip(),
        recorded_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        method='self_reported_human_review'))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('packet',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--claim',required=True)
    p.add_argument('--decision',choices=LABELS,required=True)
    p.add_argument('--reason',required=True)
    p.add_argument('--quote')
    a=p.parse_args()
    try:
        with a.packet.open('rb') as inp:
            raw=inp.read(2000001)
        if len(raw)>2000000:
            raise ValueError('Packet exceeds limit.')
        packet=json.loads(raw.decode('utf8'),object_pairs_hook=strict_object,parse_constant=reject_constant)
        data=assess(packet,a.claim,a.decision,a.reason,a.quote)
        encoded=json.dumps(data,indent=2,allow_nan=False)
        with a.output.open('x',encoding='utf8') as dest:
            dest.write(encoded+'\n')
    except (ValueError, OSError, RecursionError, TypeError, KeyError):
        p.error('Cannot export. Check the packet, quote, review fields and unused output path.')


if __name__=='__main__':
    main()
