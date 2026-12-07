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
        got = parse_gdelt_articles(http_json(f'{GDELT}?{q}'))
        for r in got: items.setdefault(r['url'], r)
        log('gdelt artlist', len(got))
    except Exception as e: log('gdelt artlist 실패', e)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).strftime('%Y-%m-%d')
    rows = sorted((r for r in items.values() if r['ts'][:10] >= cutoff), key=lambda r: r['ts'])
    write_jsonl('news.jsonl', rows)
    return rows

def parse_timeline(j):
    """GDELT timeline JSON → {YYYY-MM-DD: value}. 구조: {"timeline":[{"series":..,"data":[{"date":"20261001T000000Z","value":..}]}]}"""
    out = {}
    try: data = j['timeline'][0]['data']
    except Exception: return out
    for p in data:
        d = str(p.get('date', ''))[:8]
        if len(d) == 8 and p.get('value') is not None:
            out[f'{d[:4]}-{d[4:6]}-{d[6:]}'] = float(p['value'])
    return out

def gdelt_timeline(query, mode):
    q = urllib.parse.urlencode({'query': query, 'mode': mode, 'timespan': '3months', 'format': 'json'})
    return parse_timeline(http_json(f'{GDELT}?{q}', timeout=60))

def update_gdelt_series():
    """전체 비트코인 톤 + 분류별 뉴스량/톤. 3개월치를 받아 기존 아카이브에 덮어쓰며 누적."""
    tone = {r['date']: float(r['value']) for r in read_csv('tone.csv')}
    cat = {(r['date'], r['cat']): (float(r['vol']), r['tone']) for r in read_csv('catvol.csv')}
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        for d, v in gdelt_timeline('(bitcoin OR btc) sourcelang:english', 'timelinetone').items():
            if d < today: tone[d] = v
        log('gdelt tone', len(tone))
    except Exception as e: log('gdelt tone 실패', e)
    for name, q in CATS.items():
        time.sleep(6)
        try:
            vol = gdelt_timeline(q, 'timelinevolraw'); time.sleep(6)
            tn = gdelt_timeline(q, 'timelinetone')
            for d, v in vol.items():
                if d < today: cat[(d, name)] = (v, '' if d not in tn else tn[d])
            log('gdelt cat', name, len(vol))
        except Exception as e: log('gdelt cat 실패', name, e)
    write_csv('tone.csv', ['date', 'value'], sorted(tone.items()))
    write_csv('catvol.csv', ['date', 'cat', 'vol', 'tone'], [[d, c, v, t] for (d, c), (v, t) in sorted(cat.items())])
    return tone, cat
