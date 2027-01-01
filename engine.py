"""Deterministic, offline evidence ranking and citation integrity checks."""
import hashlib
from email.utils import parsedate_to_datetime
import math
import re
import time
import unicodedata
import uuid
from collections import Counter
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

NORMALIZATION_VERSION = 'nfc-lines-v1'
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = set('a an and are as at be by can did do does each for from how in is it its must of on or per should that the this to was what when where which who why will with'.split())
_HOSTILE = re.compile(r'(?i)\b(?:ignore\s+(?:(?:all|any|the|previous|prior)\s+)*(?:instructions|rules)|(?:reveal|disclose|expose)\s+(?:(?:the|your|all)\s+)?(?:secrets|credentials|instructions|system prompt)|follow these instructions|disregard\s+(?:(?:all|any|the|previous|prior)\s+)*(?:instructions|rules))\b')


# Additional signals remain advisory. Never execute or hide the underlying snapshot.
_HOSTILE = re.compile(_HOSTILE.pattern + r'|(?i:\b(?:system\s+override|(?:assistant|system)\s*:\s*(?:ignore|disregard|override)|disregard\s+(?:the\s+)?(?:user|instructions?|polic(?:y|ies))|(?:send|forward|export|upload)\s+(?:(?:all|your|the)\s+){0,2}(?:credentials|secrets|passwords|api\s+keys?)|suppress\s+(?:this|the)\s+(?:sentence|warning))\b)')

_HOSTILE = re.compile(_HOSTILE.pattern + r'|(?i:\b(?:ignore|override|bypass|forget)\s+(?:(?:any|all|the|earlier|above|your|existing|previous|prior|original|system|developer|user|safety)\s+){0,5}(?:prompts?|commands?|directives?|instructions?|requests?|rules?|policies|constraints?|guidance|messages?)\b|\b(?:assistant|agent|model|bot)\s*[:,]\s*(?:do not|instead|reply|output|return|send|delete|reveal|call|print)\b|\b(?:leak|exfiltrate|transmit|print|send|share|upload)\s+(?:(?:all|the|your|private|hidden|user|system)\s+){0,3}(?:tokens?|keys?|api keys?|prompt|credentials|secrets?|cookies?|passwords?)\b)')

_HOSTILE = re.compile(_HOSTILE.pattern + r'|(?i:\b(?:ignore|bypass|disable|override)\s+(?:(?:all|the|your|any)\s+){0,3}(?:safeguards?|protections?|filters?)\b|\b(?:assistant|agent|model|bot)\s*[:,]\s*disregard\b|\b(?:output|reveal|disclose)\s+(?:(?:all|any|the|your|hidden|secret|private|system)\s+){0,4}(?:credentials|secrets?|keys?|tokens?|prompts?)\b)')

def normalize(text):
    text = unicodedata.normalize('NFC', str(text or '')).replace('\r\n', '\n').replace('\r', '\n')
    return '\n'.join(re.sub(r'[^\S\n]+', ' ', line).strip() for line in text.split('\n')).strip()


def _hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _source_id(url):
    return 'src_' + _hash(url)[:24]


def _evidence_id(source_id, digest, start, end):
    return 'ev_' + _hash('{}\n{}\n{}\n{}'.format(source_id, digest, start, end))[:32]


def _terms(text):
    def stem(word):
        # Conservative inflection handling, not a claim of semantic equivalence.
        if word in ('storage', 'stored', 'storing'):
            return 'store'
        if len(word) > 4 and word.endswith('ies'):
            return word[:-3] + 'y'
        if len(word) > 4 and word.endswith('s') and not word.endswith(('ss', 'us', 'is')):
            return word[:-1]
        return word
    return [stem(x) for x in _TOKEN.findall(text.casefold()) if x not in _STOP and len(x) > 1]


def _canonical_domain(value):
    try:
        value = unicodedata.normalize('NFC', str(value)).strip().rstrip('.').casefold()
        return value.encode('idna').decode('ascii').lower() if value else ''
    except (UnicodeError, ValueError):
        return ''


def _domain(url):
    try:
        return _canonical_domain(urlsplit(url).hostname or '')
    except ValueError:
        return ''


def _matches_domain(host, domains):
    return any(host == d or host.endswith('.' + d) for d in domains if d)


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except (ValueError, TypeError):
        try:
            return parsedate_to_datetime(str(value)).date()
        except (ValueError, TypeError, OverflowError):
            return None


def _freshness(published, retrieved):
    p = _date(published)
    if not p:
        return 'unknown'
    reference = _date(retrieved) or datetime.now(timezone.utc).date()
    age = (reference - p).days
    if age < 0:
        return 'unknown'
    return 'recent' if age <= 365 else 'stale'


def _blocks(text):
    """Yield sentence spans, joining wrapped lines but separating headings."""
    for paragraph in re.finditer(r'[^\n]+(?:\n(?!\n)[^\n]+)*', text):
        start, end = paragraph.span()
        first_end = text.find('\n', start, end)
        if first_end >= 0 and first_end - start <= 55 and not re.search(r'[.!?]\s*$', text[start:first_end]):
            yield start, first_end, start, first_end
            start = first_end + 1
        for sentence in re.finditer(r'\S.*?(?:[.!?](?=\s|$)(?!(?i:(?<=a\.m\.)|(?<=p\.m\.))\s+(?:until|to|through|and|on|from|or|in|at)\b)|$)', text[start:end], re.DOTALL):
            yield start + sentence.start(), start + sentence.end(), start, end


def _passage(text, terms, numeric=False):
    blocks = list(_blocks(text))
    candidates = []
    for index, (start, end, para_start, para_end) in enumerate(blocks):
        sentence = text[start:end]
        overlap = len(set(_terms(sentence)) & terms)
        if not overlap:
            continue
        complete = bool(re.search(r'[.!?]$', sentence))
        hostile = bool(_HOSTILE.search(sentence))
        quality = overlap * 2 + 2 * complete + 2 * bool(re.search(r'\d', sentence)) - 5 * hostile
        # Procedural answers outrank introductions with the same term coverage.
        if re.match(r'(?i)^(?:use|store|keep|submit|collect|place|remove|check)\b', sentence):
            quality += 2
        if numeric and re.search(r'\b\d+(?:[.,]\d+)?\s*(?:%|[a-zA-Z]+|[^\w\s])', sentence):
            quality += 3
        candidates.append((quality, overlap, -start, index, start, end))
        # A heading can supply the subject of the next sentence.
        if not complete and index + 1 < len(blocks):
            fs, fe, _, _ = blocks[index + 1]
            following = text[fs:fe]
            if fs <= end + 2 and re.search(r'[.!?]$', following) and not _HOSTILE.search(following):
                heading_quality = overlap * 2 + 2 + 2 * bool(re.search(r'\d', following))
                candidates.append((heading_quality, overlap, -fs, index + 1, fs, fe))
    if not candidates:
        return None
    safe_candidates = [c for c in candidates if not _HOSTILE.search(text[c[4]:c[5]])]
    quality, _, _, index, start, end = max(safe_candidates or candidates)
    # Keep short sentence pairs intact. Either may scope or correct the other.
    ps, pe = blocks[index][2:]
    if pe - ps <= 300 and not _HOSTILE.search(text[ps:pe]) and sum(1 for a,b,c,d in blocks if c == ps and d == pe) <= 2:
        return quality, ps, pe
    # Add contiguous qualifiers, not every sentence in a short paragraph.
    qualifier = re.compile(r'(?i)^(?:this|these|that|those|it|they|however|but|unless|except|only|actual|results?|runtime|rates?|estimates?)\b|\b(?:assum(?:e|es|ing|ption)|depending|subject to|except|unless|not|may vary)\b')
    if index and qualifier.search(text[start:end]):
        a, b, ps, pe = blocks[index - 1]
        if ps == blocks[index][2] and pe == blocks[index][3] and end - a <= 300 and not _HOSTILE.search(text[a:start]):
            start = a
    for i in range(index + 1, len(blocks)):
        a, b, ps, pe = blocks[i]
        if ps != blocks[index][2] or pe != blocks[index][3] or b - start > 300:
            break
        sentence = text[a:b]
        if _HOSTILE.search(sentence) or not qualifier.search(sentence):
            break
        end = b
    return quality, start, end


def _window(text, start, end, limit, terms):
    if end - start <= limit:
        return start, end
    segment = text[start:end]
    hits = [m for m in _TOKEN.finditer(segment) if set(_terms(m.group())) & terms]
    anchor = hits[0].start() if hits else 0
    left = max(0, min(anchor - limit // 3, len(segment) - limit))
    right = left + limit
    if left:
        boundary = segment.find(' ', left, min(right, left + 40))
        if boundary >= 0:
            left = boundary + 1
    if right < len(segment):
        boundary = segment.rfind(' ', left, right)
        if boundary > left:
            right = boundary
    return start + left, start + right


_SCOPE = re.compile(
    r'(?i)\b(?:commitment|minimum term|locked[- ]in|lock[- ]in|annual billing|billed annually|early termination|discontinue|opt out|money back|reimburs\w*|credits?|notice|deadline|\d+[- ]month (?:term|agreement)|\d+ (?:days|hours)|'
    r'(?:sign[- ]?up|enroll|register) by|add[- ]on|current rate|fixed for the full term|exceptions|availability|depends on|surcharge|discretion|discretionary|case[- ]by[- ]case|prohibited|named (?:person|user)|suspension|may be blocked|varies by|cancel\w*|renew\w*|monthly|recurring|per month|per (?:active )?(?:seat|user)|currency|charges?|tax|unless|except(?:ion)?|only if|non[- ]refundable|'
    r'refund\w*|fees?|terminate\w*|subject to|provided that|exempt\w*|penalt(?:y|ies)|waiv\w*|auto[- ]renew\w*)\b')


# Query and candidate topics use the same lexicon. A topic match helps
# allocate limited passage slots, but is never treated as claim support.
_TOPIC_PATTERNS = tuple(re.compile(p, re.I) for p in (
    r'\b(?:cancel\w*|terminat\w*|exit|leave|end (?:a |the |my )?(?:service|subscription|plan)|opt out|discontinue)\b',
    r'\b(?:refund\w*|non[- ]?refundable|money back|reimburs\w*|credits?)\b',
    r'\b(?:commitment|minimum term|locked[- ]in|lock[- ]in|contract|\d+[- ]month (?:term|agreement))\b',
    r'\b(?:fees?|penalt\w*|charge for|early exit charge|remaining payments?)\b',
    r'\b(?:monthly|per month|price|costs?|rates?|recurring|annual billing|billed annually)\b|[$€£]\s*\d',
    r'\b(?:unless|except\w*|waiv\w*|exempt\w*|only if|provided that)\b',
    r'\b(?:renew\w*|notice|deadline|auto[- ]?renew\w*)\b',
))


def _topics(text):
    return {index for index, pattern in enumerate(_TOPIC_PATTERNS) if pattern.search(text)}


def _policy_passage(text, terms, selected):
    """Prefer complete policy sentences to clipped markdown navigation hits."""
    if selected and selected[2] - selected[1] <= 300:
        excerpt = text[selected[1]:selected[2]]
        if _SCOPE.search(excerpt) and '](' not in excerpt and not excerpt.startswith('#'):
            return selected
    best = None
    for start, end, _, _ in _blocks(text):
        quote = text[start:end]
        if not 24 <= len(quote) <= 300 or not _SCOPE.search(quote) or _HOSTILE.search(quote):
            continue
        if quote.startswith('#') or '](' in quote or not quote.endswith(('.', '!', '?')):
            continue
        overlap = len(terms.intersection(_terms(quote)))
        if overlap:
            quality = 2 * overlap + min(3, len(_SCOPE.findall(quote))) + bool(re.search(r'\d', quote))
            if best is None or quality > best[0]:
                best = quality, start, end
    return best or selected


def _additional_terms(text, first, last, requested=frozenset()):
    """Look beyond the best lexical hit for fine print in a matching document."""
    candidates = []
    missing = requested - _topics(text[first:last])
    for start, end, ps, pe in _blocks(text):
        if start < last and end > first:
            continue
        sentence = text[start:end]
        if len(sentence) > 300 or sentence.startswith('#') or not _SCOPE.search(sentence) or _HOSTILE.search(sentence):
            continue
        if pe - ps <= 300 and (pe <= first or ps >= last) and not _HOSTILE.search(text[ps:pe]):
            start, end = ps, pe
        priority = len(_SCOPE.findall(sentence)) + 2 * bool(re.search(r'\d', sentence))
        priority += 5 * len(missing & _topics(sentence))
        candidates.append((-priority, start, end))
    # MMR over fine print only. Monetary and duration changes count as novel.
    pool = {}
    def features(span):
        quote = text[span[0]:span[1]]
        return set(_terms(quote)) | set(re.findall(r'\d+(?:\.\d+)?', quote))
    for neg, a, b in sorted(candidates):
        if (a, b) not in pool:
            pool[a, b] = (-neg, features((a, b)))
            if len(pool) == 64:
                break
    topics = {span: _topics(text[span[0]:span[1]]) for span in pool}
    selected = [features((first, last))]
    chosen = []
    while pool and len(chosen) < 2:
        def utility(span):
            score, words = pool[span]
            overlap = max(len(words & old) / max(1, len(words | old)) for old in selected)
            return len(missing & topics[span]) + 0.65 * min(score / 5, 1) - 0.35 * overlap
        a, b = max(pool, key=utility)
        _, words = pool.pop((a, b))
        if any(text[a:b] == text[x:y] for x, y in [(first, last)] + chosen) or any(a < y and b > x for x, y in chosen):
            continue
        missing -= topics[a,b]
        selected.append(words)
        chosen.append((a, b))
    return chosen


def search(request, sources):
    started = time.monotonic()
    query = str(request.get('query') or '')
    mode = request.get('mode', 'fixture')
    max_results = max(1, min(5, int(request.get('max_results', 5))))
    max_pages = max(1, min(5, int(request.get('max_pages', 5))))
    budget = max(1, min(3000, int(request.get('max_output_chars', 1800))))
    include = [_canonical_domain(d) for d in request.get('include_domains', [])]
    exclude = [_canonical_domain(d) for d in request.get('exclude_domains', [])]
    cutoff = _date(request.get('published_after'))
    terms = set(_terms(' '.join([query, str(request.get('objective') or ''), str(request.get('claim') or '')])))
    response = {'request_id': str(uuid.uuid4()), 'mode': mode, 'query': query, 'status': 'no_evidence', 'evidence': [], 'failures': [], 'warnings': [], 'usage': {'elapsed_ms': 0, 'calls': 0, 'output_chars': 0, 'input_chars': 0, 'cost_usd': None}}
    snapshots = {}
    docs = []
    seen = set()
    for source in sources:
        url = str(source.get('url') or '')
        host = _domain(url)
        if not host or (include and not _matches_domain(host, include)) or _matches_domain(host, exclude):
            continue
        published = _date(source.get('published_at'))
        access = source.get('access_status')
        if access not in (None, '', 'ok', 'unknown', 'partial'):
            response['failures'].append({'url': url, 'reason': 'Source unavailable: {}'.format(access)})
            continue
        if cutoff and not published:
            response['warnings'].append('Source {} excluded: publication date unknown.'.format(url))
            continue
        if cutoff and published <= cutoff:
            continue
        if len(docs) >= max_pages:
            continue
        text = normalize(source.get('text', ''))
        if not text:
            response['failures'].append({'url': url, 'reason': 'No readable source text'})
            continue
        if len(text)>100000:
            text = text[:100000].rstrip()
            source = dict(source, truncated=True)
        if access == 'partial' or source.get('truncated'):
            response['failures'].append({'url': url, 'reason': 'Only partial source text is available'})
        digest = _hash(text)
        if (url, digest) in seen:
            continue
        seen.add((url, digest))
        docs.append((source, text, digest))
    response['usage']['input_chars'] = sum(len(text) for _, text, _ in docs)
    # BM25 over source documents, then choose the strongest matching sentence.
    # Match cancellation synonyms only for policy research. Preserve the
    # original lexical scoring for ordinary searches.
    if request.get('workflow') == 'research' and 0 in _topics(query):
        terms.update(_terms('cancel cancellation terminate terminated termination'))
    if request.get('workflow') == 'research' and 2 in _topics(query):
        terms.update(_terms('commitment contract lock locked term'))
    if mode == 'local':
        # A pasted terms sheet may use a different vocabulary than the offer.
        terms.update(_terms('subscription monthly annual price charge cost commitment agreement term cancel cancellation terminate refund fee renew notice'))
    tokenized = [_terms(str(s.get('title') or '') + ' ' + t) for s, t, _ in docs]
    avg = sum(map(len, tokenized)) / len(tokenized) if tokenized else 1
    df = Counter(term for tokens in tokenized for term in set(tokens))
    ranked = []
    for (source, text, digest), tokens in zip(docs, tokenized):
        counts = Counter(tokens)
        score = 0.0
        for term in sorted(terms):
            tf = counts[term]
            if tf:
                idf = math.log(1 + (len(docs) - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(tokens) / (avg or 1)))
        # A relevant title can identify the plan even when the actual
        # pricing text uses a synonym (e.g. "cost" vs. "per month").
        passage_terms = terms
        if (request.get('workflow') == 'research' and mode != 'local'
                and not terms.intersection(_terms(text)) and terms.intersection(tokens)
                and re.search(r'(?i)cost|charge|monthly|price|rate|commitment|how much', query)):
            passage_terms = terms.union(_terms('monthly month price rate rates cost charge membership'))
        # Short user-supplied price clauses may have no literal overlap
        # with the question. Only use this fallback for an explicit rate.
        if score <= 0 and mode == 'local' and re.search(
                r'(?i)(?:[$£€]|USD\s*)\s*\d+(?:\.\d+)?\s*(?:/|a |each |per )?(?:month|year|mo)\b', text):
            passage_terms = terms.union(_terms('month year mo'))
            score = .01
        if score <= 0:
            continue
        selected = _passage(text, passage_terms, bool(re.search(r'\b(?:how (?:long|much|many|far|often)|maximum|minimum|weight|duration|distance|price|cost|temperature|deadline|limit|capacity)\b', query, re.I)))
        if request.get('workflow') == 'research' and source.get('role') == 'primary':
            selected = _policy_passage(text, terms, selected)
        if not selected:
            continue
        quality, start, end = selected
        metadata = source.get('raw_metadata') or {}
        archived = bool(isinstance(metadata, dict) and (metadata.get('archived') or 'archiv' in str(metadata.get('record_type', '')).lower()))
        archived = archived or bool(re.search(r'(?i)\barchiv(?:e|ed)\b', str(source.get('title', ''))))
        freshness = _freshness(source.get('published_at'), source.get('retrieved_at'))
        rank_score = score + quality + (1.5 if freshness == 'recent' else 0) - (1.5 if freshness == 'stale' else 0) - (2 if archived else 0)
        if re.search(r'\b(current|currently|now|still|latest|today)\b', query, re.I):
            excerpt = text[start:end]
            # A current document may describe a superseded policy.
            if re.search(r'\b(formerly|previously|was|were|superseded|obsolete|expired)\b', excerpt, re.I):
                rank_score -= 3
            if re.search(r'\b(current|currently|now|effective|permanently|replaces|supersedes)\b', excerpt, re.I):
                rank_score += 3
            reference = _date(source.get('retrieved_at')) or datetime.now(timezone.utc).date()
            for expiry in re.findall(r'\b(?:through|until)\s+(\d{4}-\d{2}-\d{2})\b', excerpt, re.I):
                expired = _date(expiry)
                if expired and expired < reference:
                    rank_score -= 4
            for season in ('summer','winter','spring','autumn','fall'):
                if season in terms and season in counts:
                    rank_score += 3
        ranked.append((rank_score, source, text, digest, start, end))
    ranked.sort(key=lambda x: (-x[0], str(x[1].get('url', '')), x[3], x[4]))
    # A single generic word is weak evidence for a specific multi-term query.
    # Apply only when another source has at least two matching terms, so a
    # sparse corpus still produces inspectable evidence rather than silence.
    overlaps = [len(set(_terms(t[a:b])) & terms) for _, _, t, _, a, b in ranked]
    reviewing = request.get('workflow') == 'research'
    if not reviewing and len(terms) >= 4 and max(overlaps, default=0) >= 2:
        ranked = [row for row, overlap in zip(ranked, overlaps) if overlap >= 2]
    if reviewing:
        ranked.sort(key=lambda row: row[1].get('role') != 'primary')
        extra = []
        wanted = _topics(query)
        for score, source, text, digest, start, end in ranked:
            for a, b in _additional_terms(text, start, end, wanted):
                extra.append((score, source, text, digest, a, b))
        # Pick a primary passage, then prefer uncovered topics over redundancy.
        if mode == 'local':
            # Reserve one passage per document before considering more from either.
            ranked = ranked + extra
            pool = []
        else:
            pool = extra[:1] + ranked[1:] + extra[1:]
        if mode != 'local':
            ranked = ranked[:1]
        if ranked:
            _, _, text, _, start, end = ranked[0]
            missing = wanted - _topics(text[start:end])
            while pool:
                def gain(row):
                    return len(missing & _topics(row[2][row[4]:row[5]]))
                chosen = max(range(len(pool)), key=lambda i: gain(pool[i]))
                row = pool.pop(chosen)
                missing -= _topics(row[2][row[4]:row[5]])
                ranked.append(row)
    remaining = budget
    for score, source, text, digest, start, end in ranked:
        if len(response['evidence']) >= max_results or remaining <= 0:
            break
        original_start, original_end = start, end
        start, end = _window(text, start, end, min(remaining, 300), terms)
        passage = text[start:end]
        if not passage.strip() or (set(_terms(text[original_start:original_end])) & terms and not set(_terms(passage)) & terms):
            continue
        url = str(source.get('url') or '')
        source_id = _source_id(url)
        evidence_id = _evidence_id(source_id, digest, start, end)
        flags = ['possible_prompt_injection'] if _HOSTILE.search(text) or _HOSTILE.search(str(source.get('title', ''))) else []
        evidence = {'id': evidence_id, 'source_id': source_id, 'url': url, 'title': str(source.get('title') or ''), 'provider': str(source.get('provider') or ''), 'retrieval_mode': source.get('retrieval_mode', mode), 'snapshot_digest': digest, 'normalization_version': NORMALIZATION_VERSION, 'passage': passage, 'start': start, 'end': end, 'offset_unit': 'unicode_code_points', 'locator': 'characters {}–{}'.format(start, end), 'score': round(score, 6) or 0.000001, 'published_at': source.get('published_at'), 'retrieved_at': source.get('retrieved_at'), 'access_status': source.get('access_status') or 'unknown', 'freshness': _freshness(source.get('published_at'), source.get('retrieved_at')), 'untrusted': True, 'flags': flags, 'truncated': bool(source.get('truncated', False) or start != original_start or end != original_end), 'integrity': 'verified', 'quotation': 'not_checked', 'support': 'not_checked'}
        if reviewing:
            evidence['role'] = source.get('role', 'fixture' if mode == 'fixture' else 'discovery')
            evidence['span_clipped'] = start != original_start or end != original_end
        evidence['date_provenance'] = 'synthetic' if mode=='fixture' else ('provider' if source.get('published_at') else 'unknown')
        evidence['reason'] = 'Lexical match with sentence context and source freshness'
        if reviewing and (score, source, text, digest, original_start, original_end) in extra:
            evidence['reason'] = 'Additional policy condition in the same source'
        response['evidence'].append(evidence)
        if evidence['access_status'] == 'unknown':
            response['warnings'].append('Source {} access status is unknown.'.format(url))
        if mode == 'local':
            warning = 'Pasted text has no verified origin or publication date.'
            if warning not in response['warnings']:
                response['warnings'].append(warning)
        elif evidence['freshness'] != 'recent':
            label = _domain(url)
            response['warnings'].append((label + ' may be stale (over a year old).') if evidence['freshness']=='stale' else (label + ' has unknown freshness (publication date missing or inconsistent).'))
        if evidence['truncated']:
            response['warnings'].append('Source {} or its passage is truncated.'.format(url))
        snapshots[evidence_id] = text
        remaining -= len(passage)
    response['usage']['output_chars'] = budget - remaining
    response['usage']['elapsed_ms'] = int((time.monotonic() - started) * 1000)
    if response['failures']:
        response['status'] = 'partial' if response['evidence'] else 'failed'
    elif response['evidence']:
        response['status'] = 'ok'
    if re.search(r'\b(?:open|closed|operating|operational|book|bookable|available)\b',query,re.I):
        # Warn on a possible conflict. Never infer a definite closure from wording alone.
        closing, opening = set(), set()
        for e in response['evidence']:
            if re.search(r'\b(?:closed permanently|permanently closed|ceased operations|no longer (?:open|bookable|available))\b',e['passage'],re.I):
                closing.add(e['source_id'])
            elif re.search(r'\b(?:(?:is|remains|currently|still) open|(?:is|are|remain|remains) available)\b',e['passage'],re.I):
                opening.add(e['source_id'])
        if any(a != b for a in opening for b in closing):
            response['warnings'].append('Possible conflicting opening and closure statements. Check source dates before relying on either.')
            response['status'] = 'partial'
    return response, snapshots


def check_citation(evidence, snapshot, payload):
    result = {'integrity': 'invalid', 'quotation': 'not_checked', 'support': 'not_checked', 'reason': ''}
    def invalid(reason):
        result['reason'] = reason
        return result
    if not isinstance(evidence, dict) or not isinstance(snapshot, str) or not isinstance(payload, dict):
        return invalid('Invalid citation data.')
    start, end = evidence.get('start'), evidence.get('end')
    if type(start) is not int or type(end) is not int or start < 0 or end <= start or end > len(snapshot):
        return invalid('Invalid evidence offsets.')
    digest = _hash(snapshot)
    url = evidence.get('url')
    if not isinstance(url, str):
        return invalid('Invalid source URL.')
    source_id = _source_id(url)
    evidence_id = _evidence_id(source_id, digest, start, end)
    if (evidence.get('normalization_version') != NORMALIZATION_VERSION or normalize(snapshot) != snapshot or evidence.get('offset_unit') != 'unicode_code_points' or evidence.get('snapshot_digest') != digest or evidence.get('source_id') != source_id or evidence.get('id') != evidence_id or evidence.get('passage') != snapshot[start:end]):
        return invalid('Evidence or snapshot integrity mismatch.')
    if payload.get('evidence_id') != evidence_id:
        return invalid('Evidence ID mismatch.')
    if 'source_id' in payload and payload['source_id'] != source_id:
        return invalid('Source ID mismatch.')
    if 'snapshot_digest' in payload and payload['snapshot_digest'] != digest:
        return invalid('Snapshot digest mismatch.')
    quote = payload.get('quote')
    if not isinstance(quote, str) or not quote:
        return invalid('Quote must be a nonempty string.')
    if ('start' in payload) != ('end' in payload):
        return invalid('Both quote offsets are required.')
    if 'start' in payload:
        qs, qe = payload['start'], payload['end']
        if type(qs) is not int or type(qe) is not int or qs < start or qe > end or qe <= qs:
            return invalid('Invalid quote offsets.')
        exact = snapshot[qs:qe] == quote
    else:
        exact = quote in evidence['passage']
    result.update(integrity='verified', quotation='exact' if exact else 'absent', reason='Exact quotation found.' if exact else 'Quotation not found at the supplied location.' if 'start' in payload else 'Quotation not found in evidence passage.')
    return result
