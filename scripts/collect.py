"""데이터 수집. 각 소스가 실패해도 다른 소스는 계속 진행해요(실패는 로그로 남김)."""
import csv, json, os, time, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

UA = {'User-Agent': 'btc-weekly/1.0 (personal research; github actions)'}
DATA = os.path.join(os.path.dirname(__file__), '..', 'data')

RSS_FEEDS = {
    'CoinDesk': 'https://www.coindesk.com/arc/outboundfeeds/rss/',
    'Cointelegraph': 'https://cointelegraph.com/rss',
    'Decrypt': 'https://decrypt.co/feed',
    'Bitcoin Magazine': 'https://bitcoinmagazine.com/.rss/full/',
}
GDELT = 'https://api.gdeltproject.org/api/v2/doc/doc'
CATS = {  # GDELT 질의(뉴스량 급증일 = 이벤트). OR 그룹은 중첩 불가.
    'ETF': '"bitcoin etf" sourcelang:english',
    '규제': '("bitcoin ban" OR "crypto regulation" OR "SEC crypto" OR "crypto lawsuit") sourcelang:english',
    '해킹·사고': '("crypto hack" OR "exchange hack" OR "bitcoin exploit" OR "crypto theft") sourcelang:english',
    '금리·매크로': 'bitcoin ("rate cut" OR "rate hike" OR "federal reserve") sourcelang:english',
    '기관·기업': '("bitcoin treasury" OR "buys bitcoin" OR "bitcoin reserve") sourcelang:english',
    '급락·청산': '("bitcoin crash" OR "bitcoin plunge" OR "bitcoin liquidations") sourcelang:english',
}

def log(*a): print('[collect]', *a, flush=True)

def http_get(url, timeout=30, retries=3, pause=3):
    last = None
    for k in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e; time.sleep(pause * (k + 1))
    raise RuntimeError(f'{url[:80]} … {last}')

def http_json(url, **kw): return json.loads(http_get(url, **kw).decode('utf-8', 'replace'))

# ---------------------------------------------------------------- GDELT 전용 클라이언트
# GDELT는 요청 간격(대략 5초)을 요구하고, 공유 IP(GitHub Actions)에선 429가 자주 나요.
# → 호출 사이 간격 확보, 429면 길게 기다렸다 재시도, 연속 실패하면 이번 실행에서는 GDELT를 포기(나머지 소스는 계속).
import urllib.error
_G = {'head': '', 'last': 0.0, 'fails': 0, 'down': False, 'start': None}
G_GAP, G_BUDGET, G_MAX_FAILS = 7.0, 9 * 60, 2
MAX_CATS = 1
_sleep = time.sleep   # 테스트에서 교체 가능

def gdelt_json(url, timeout=60, waits=(25, 60, 90)):
    if _G['start'] is None: _G['start'] = time.time()
    if _G['down'] or time.time() - _G['start'] > G_BUDGET:
        _G['down'] = True; raise RuntimeError('GDELT 건너뜀(이번 실행 한도/연속 실패)')
    last = None
    for attempt in range(len(waits) + 1):
        gap = G_GAP - (time.time() - _G['last'])
        if gap > 0: _sleep(gap)
        _G['last'] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                body = r.read().decode('utf-8', 'replace')
            _G['head'] = body[:300]
            j = json.loads(body)                      # 제한/오류 시 GDELT는 JSON이 아닌 문장을 줄 때가 있어요
            _G['fails'] = 0
            return j
        except urllib.error.HTTPError as e:
            last = e
            ra = e.headers.get('Retry-After') if e.headers else None
            wait = int(ra) if (ra and ra.isdigit()) else (waits[attempt] if attempt < len(waits) else 0)
        except Exception as e:
            last = e; wait = waits[attempt] if attempt < len(waits) else 0
        if attempt < len(waits):
            log('GDELT 재시도', attempt + 1, last, f'{wait}s 대기'); _sleep(min(wait, 120))
    _G['fails'] += 1
    if _G['fails'] >= G_MAX_FAILS: _G['down'] = True
    raise RuntimeError(f'GDELT 실패: {last}')

# ---------------------------------------------------------------- CSV/JSONL 아카이브
def read_csv(name):
    p = os.path.join(DATA, name)
    if not os.path.exists(p): return []
    with open(p, newline='', encoding='utf-8') as f: return list(csv.DictReader(f))

def write_csv(name, header, rows):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, name), 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f); w.writerow(header); w.writerows(rows)

def read_jsonl(name):
    p = os.path.join(DATA, name)
    if not os.path.exists(p): return []
    with open(p, encoding='utf-8') as f: return [json.loads(l) for l in f if l.strip()]

def write_jsonl(name, rows):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, name), 'w', encoding='utf-8') as f:
        for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')

# ---------------------------------------------------------------- 시세
def fetch_prices_coinbase(days=420):
    """Coinbase Exchange 일봉: [time, low, high, open, close, volume], 요청당 최대 300개."""
    out, end = {}, datetime.now(timezone.utc)
    left = days
    while left > 0:
        span = min(299, left); start = end - timedelta(days=span)
        q = urllib.parse.urlencode({'granularity': 86400, 'start': start.strftime('%Y-%m-%dT%H:%M:%SZ'), 'end': end.strftime('%Y-%m-%dT%H:%M:%SZ')})
        for t, lo, hi, op, cl, vol in http_json(f'https://api.exchange.coinbase.com/products/BTC-USD/candles?{q}'):
            out[datetime.fromtimestamp(t, timezone.utc).date().isoformat()] = [op, hi, lo, cl, vol]
        end = start - timedelta(days=1); left -= span + 1; time.sleep(0.6)
    return out

def fetch_prices_coingecko():
    j = http_json('https://api.coingecko.com/api/v3/coins/bitcoin/market_chart?vs_currency=usd&days=365&interval=daily')
    out = {}
    for ms, p in j['prices']:
        out[datetime.fromtimestamp(ms / 1000, timezone.utc).date().isoformat()] = [p, p, p, p, 0]
    return out

def update_prices():
    old = {r['date']: [float(r[k]) for k in ('open', 'high', 'low', 'close', 'volume')] for r in read_csv('prices.csv')}
    new = {}
    for name, fn in (('Coinbase', fetch_prices_coinbase), ('CoinGecko', fetch_prices_coingecko)):
        try: new = fn(); log('prices', name, len(new)); break
        except Exception as e: log('prices 실패', name, e)
    old.update(new)
    write_csv('prices.csv', ['date', 'open', 'high', 'low', 'close', 'volume'], [[d] + v for d, v in sorted(old.items())])
    return old

def update_long(years_days=3800):
    """차트용 장기(최대 10년) 일별 종가. 처음엔 한꺼번에(요청 13번쯤) 받고, 이후엔 최근 30일만 이어붙여요.
    모델은 이 파일을 쓰지 않아요(검증 결과가 바뀌지 않게)."""
    old = {r['date']: float(r['close']) for r in read_csv('prices_long.csv')}
    today = datetime.now(timezone.utc).date()
    need_full = (not old) or min(old) > (today - timedelta(days=3600)).isoformat()
    try:
        got = fetch_prices_coinbase(years_days if need_full else 30)
        for d, v in got.items(): old[d] = v[3]
        log('prices_long', 'Coinbase', len(got), '(전체)' if need_full else '(최근)')
    except Exception as e: log('prices_long 실패', e)
    if old: write_csv('prices_long.csv', ['date', 'close'], sorted(old.items()))
    return old

# ---------------------------------------------------------------- Fear & Greed
def update_fng():
    old = {r['date']: float(r['value']) for r in read_csv('fng.csv')}
    try:
        j = http_json('https://api.alternative.me/fng/?limit=0&format=json')
        for r in j['data']:
            old[datetime.fromtimestamp(int(r['timestamp']), timezone.utc).date().isoformat()] = float(r['value'])
        log('fng', len(old))
    except Exception as e: log('fng 실패', e)
    write_csv('fng.csv', ['date', 'value'], sorted(old.items()))
    return old

# ---------------------------------------------------------------- 뉴스
def parse_rss(xml_bytes, source):
    out = []
    root = ET.fromstring(xml_bytes)
    for it in root.iter('item'):
        title = (it.findtext('title') or '').strip(); link = (it.findtext('link') or '').strip()
        pd = it.findtext('pubDate')
        if not title or not link: continue
        try: ts = parsedate_to_datetime(pd).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        except Exception: ts = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        out.append({'ts': ts, 'source': source, 'title': title, 'url': link})
    return out

def parse_gdelt_articles(j):
    out = []
    for a in (j.get('articles') or []):
        sd = a.get('seendate', '')
        try: ts = datetime.strptime(sd, '%Y%m%dT%H%M%SZ').strftime('%Y-%m-%dT%H:%M:%SZ')
        except Exception: continue
        if a.get('title') and a.get('url'): out.append({'ts': ts, 'source': a.get('domain') or 'gdelt', 'title': a['title'].strip(), 'url': a['url']})
    return out

def update_news(keep_days=400):
    items = {r['url']: r for r in read_jsonl('news.jsonl')}
    for src, url in RSS_FEEDS.items():
        try:
            got = parse_rss(http_get(url), src)
            for r in got: items.setdefault(r['url'], r)
            log('rss', src, len(got))
        except Exception as e: log('rss 실패', src, e)
    try:
        q = urllib.parse.urlencode({'query': '(bitcoin OR btc) sourcelang:english', 'mode': 'artlist', 'maxrecords': 250, 'timespan': '7d', 'sort': 'datedesc', 'format': 'json'})
        got = parse_gdelt_articles(gdelt_json(f'{GDELT}?{q}'))
        for r in got: items.setdefault(r['url'], r)
        log('gdelt artlist', len(got))
    except Exception as e: log('gdelt artlist 실패', e)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).strftime('%Y-%m-%d')
    rows = sorted((r for r in items.values() if r['ts'][:10] >= cutoff), key=lambda r: r['ts'])
    write_jsonl('news.jsonl', rows)
    return rows

def parse_timeline(j):
    """GDELT timeline JSON → {YYYY-MM-DD: value}. 시리즈가 여러 개여도 첫 번째 비어있지 않은 것을 쓰고,
    날짜는 20261001T000000Z / 2026-10-01 / 20261001 모두 받아요."""
    out = {}
    tl = j.get('timeline') if isinstance(j, dict) else None
    if not isinstance(tl, list): return out
    for ser in tl:
        data = ser.get('data') if isinstance(ser, dict) else None
        if not data: continue
        for p in data:
            d = str(p.get('date', '')).replace('-', '')[:8]
            v = p.get('value')
            if len(d) == 8 and d.isdigit() and v is not None:
                try: out[f'{d[:4]}-{d[4:6]}-{d[6:]}'] = float(v)
                except (TypeError, ValueError): pass
        if out: break
    return out

SPANS = ('3months', '90d', '12w')   # 빈 응답({})이면 다음 표기로 한 번씩 더 시도
def gdelt_timeline(query, mode):
    for span in SPANS:
        q = urllib.parse.urlencode({'query': query, 'mode': mode, 'timespan': span, 'format': 'json'})
        res = parse_timeline(gdelt_json(f'{GDELT}?{q}'))
        if res: return res
        log('GDELT 빈 타임라인', mode, span, '응답 앞부분:', repr(_G.get('head', ''))[:200])
    return {}

def update_gdelt_series(force=False):
    """전체 비트코인 톤 + 분류별 뉴스량/톤. 3개월치를 받아 기존 아카이브에 덮어쓰며 누적.
    이미 어제까지 채워져 있으면(하루 한 번이면 충분) 건너뛰어서 GDELT 호출을 아껴요."""
    tone = {r['date']: float(r['value']) for r in read_csv('tone.csv')}
    cat = {(r['date'], r['cat']): (float(r['vol']), r['tone']) for r in read_csv('catvol.csv')}
    today = datetime.now(timezone.utc).date().isoformat()
    yday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    def fresh_cat(name): return any(k == (yday, name) for k in cat)
    if force or yday not in tone:
        try:
            for d, v in gdelt_timeline('(bitcoin OR btc) sourcelang:english', 'timelinetone').items():
                if d < today: tone[d] = v
            log('gdelt tone', len(tone))
        except Exception as e: log('gdelt tone 실패', e)
    else: log('gdelt tone 최신 → 건너뜀')
    # 429를 줄이려고 한 번에 가장 오래된 분류 MAX_CATS개만 갱신(여러 번 돌면 전부 채워짐)
    def newest(name): return max([k[0] for k in cat if k[1] == name] or [''])
    todo = [n for n in sorted(CATS, key=newest) if force or not fresh_cat(n)]
    for n in CATS:
        if n not in todo: log('gdelt cat 최신 → 건너뜀', n)
    for name in todo[:(len(CATS) if force else MAX_CATS)]:
        q = CATS[name]
        try:
            vol = gdelt_timeline(q, 'timelinevolraw')
            try: tn = gdelt_timeline(q, 'timelinetone')
            except Exception as e: tn = {}; log('gdelt cat 톤 실패', name, e)
            for d, v in vol.items():
                if d < today: cat[(d, name)] = (v, '' if d not in tn else tn[d])
            log('gdelt cat', name, len(vol))
        except Exception as e: log('gdelt cat 실패', name, e)
    write_csv('tone.csv', ['date', 'value'], sorted(tone.items()))
    write_csv('catvol.csv', ['date', 'cat', 'vol', 'tone'], [[d, c, v, t] for (d, c), (v, t) in sorted(cat.items())])
    return tone, cat
