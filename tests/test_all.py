import json, math, os, random, sys
from datetime import date, timedelta, datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import model, collect, run

def synth(n=600, signal=0.0, seed=1):
    """합성 시세: signal>0이면 F&G가 높을수록 다음 주 수익이 높아지도록 설계(검증기가 이걸 잡아내는지 확인용)."""
    rnd = random.Random(seed); d0 = date(2025, 1, 1); f = 0.5; c = 30000.0
    prices, fng = [], {}
    for k in range(n):
        d = (d0 + timedelta(days=k)).isoformat()
        f = min(1, max(0, 0.97 * f + 0.03 * 0.5 + rnd.gauss(0, 0.05)))
        fng[d] = f * 100
        c *= math.exp(signal * (f - 0.5) * 0.02 + rnd.gauss(0, 0.02))
        prices.append((d, c))
    return prices, fng

def test_no_leakage():
    p, fng = synth(300)
    a = model.build_rows(p, fng)
    p2 = p[:200] + [(d, c * 5) for d, c in p[200:]]          # 200일 이후 가격을 완전히 바꿈
    b = model.build_rows(p2, fng)
    for ra, rb in zip(a, b):
        if ra['i'] < 200:
            assert ra['f'] == rb['f'], ra['date']
    print('ok no_leakage')

def test_logit_learns():
    rnd = random.Random(3); X, y = [], []
    for _ in range(400):
        x1, x2 = rnd.gauss(0, 1), rnd.gauss(0, 1); X.append([x1, x2]); y.append(1 if x1 + rnd.gauss(0, .5) > 0 else 0)
    m = model.fit_logit(X, y, 1.0)
    assert model.predict_p(m, [2, 0]) > 0.9 and model.predict_p(m, [-2, 0]) < 0.1
    assert abs(m['w'][2]) < abs(m['w'][1]) / 3
    print('ok logit')

def test_walkforward_detects_signal_and_noise():
    p, fng = synth(700, signal=1.0, seed=2)
    rows = model.build_rows(p, fng)
    sc = model.score(model.walk_forward(rows, model.FEATURE_SETS['fng']))
    assert sc['enough'] and sc['acc_model'] > 0.58 and sc['brier_model'] < sc['brier_base'], sc
    p, fng = synth(700, signal=0.0, seed=5)
    rows = model.build_rows(p, fng)
    sc0 = model.score(model.walk_forward(rows, model.FEATURE_SETS['fng']))
    assert sc0['acc_model'] < 0.60 and not sc0['skill'], sc0      # 신호가 없으면 '예측력 없음'이 나와야 함
    print('ok walkforward', round(sc['acc_model'], 3), round(sc0['acc_model'], 3), 'skill', sc['skill'], sc0['skill'])

def test_train_excludes_unknown_labels():
    p, fng = synth(400, signal=1.0)
    rows = model.build_rows(p, fng); R = model.usable(rows, model.FEATURE_SETS['fng'])
    preds = model.walk_forward(rows, model.FEATURE_SETS['fng'])
    assert preds[0]['date'] == R[150 + model.H]['date']
    print('ok purge')

def test_lexicon():
    s = model.score_headline
    assert s('SEC approves spot Bitcoin ETF as inflows hit record')['label'] == 'bull'
    assert s('Exchange hacked, $200M stolen')['label'] == 'bear'
    assert s('Bitcoin plunges as Fed signals rate hike')['label'] == 'bear'
    assert s('Bitcoin surges to all-time high on rate cut hopes')['score'] >= 3
    assert s('Developers discuss wallet UX')['label'] == 'neutral'
    print('ok lexicon')

def test_parsers():
    rss = b'''<rss><channel><item><title>Bitcoin ETF inflows rise</title><link>https://x/1</link><pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate></item>
<item><title></title><link>https://x/2</link></item></channel></rss>'''
    r = collect.parse_rss(rss, 'T'); assert len(r) == 1 and r[0]['ts'] == '2026-12-05T10:00:00Z'
    g = collect.parse_gdelt_articles({'articles': [{'url': 'https://y', 'title': 'Hello', 'seendate': '20261206T101500Z', 'domain': 'y.com'}, {'url': 'u', 'title': 't', 'seendate': 'bad'}]})
    assert len(g) == 1 and g[0]['ts'] == '2026-12-06T10:15:00Z'
    t = collect.parse_timeline({'timeline': [{'series': 'x', 'data': [{'date': '20261201T000000Z', 'value': -1.5}, {'date': '20261202T000000Z', 'value': 2}]}]})
    assert t == {'2026-12-01': -1.5, '2026-12-02': 2.0}
    assert collect.parse_timeline({'oops': 1}) == {}
    print('ok parsers')

def test_event_study():
    p, _ = synth(200, 0)
    vol, tone = {}, {}
    d0 = date.fromisoformat(p[0][0])
    for k in range(200):
        d = (d0 + timedelta(days=k)).isoformat(); vol[d] = 100 + (k % 3); tone[d] = 0.0
    for k in (80, 120):                             # 급증 + 악재 톤
        d = (d0 + timedelta(days=k)).isoformat(); vol[d] = 900; tone[d] = -3.0
    ev = model.event_study({'테스트': vol}, {'테스트': tone}, p)
    bear = [r for r in ev['rows'] if r['dir'] == 'bear'][0]
    assert bear['n'] == 2 and bear['n7'] == 2
    print('ok event_study')

def test_summarize_news():
    items = [{'ts': '2026-12-05T10:00:00Z', 'source': 'a', 'title': 'Bitcoin surges to all-time high', 'url': 'u1'},
             {'ts': '2026-12-04T10:00:00Z', 'source': 'a', 'title': 'Exchange hacked', 'url': 'u2'},
             {'ts': '2026-11-25T10:00:00Z', 'source': 'a', 'title': 'Old news crash', 'url': 'u3'}]
    s = model.summarize_news(items, '2026-12-06')
    assert s['n_week'] == 2 and s['bull'] == 1 and s['bear'] == 1 and s['index'] == 0
    print('ok news')

def test_end_to_end_json():
    p, fng = synth(520, signal=0.5, seed=7)
    pr = dict(p)
    now = datetime.fromisoformat(p[-1][0] + 'T12:00:00+00:00') + timedelta(days=1)
    summary, nsum, ev, hist = run.analyze(pr, fng, {}, {}, {}, [], now=now)
    json.dumps([summary, nsum, ev, hist])
    pr_ = summary['prediction']
    assert 0 < pr_['p_up'] < 1 and pr_['price_range']['lo'] < pr_['price_range']['hi']
    assert summary['backtest']['sets']['fng']['enough'] and not summary['backtest']['sets']['news']['enough']
    print('ok end_to_end p_up=', round(pr_['p_up'], 3))

def test_gdelt_backoff():
    import urllib.error, io
    calls = {'n': 0}; sleeps = []
    collect._sleep = lambda x: sleeps.append(x)
    class R:
        def __init__(s, b): s.b = b
        def read(s): return s.b
        def __enter__(s): return s
        def __exit__(s, *a): return False
    def fake(req, timeout=0):
        calls['n'] += 1
        if calls['n'] <= 2: raise urllib.error.HTTPError('u', 429, 'Too Many', {}, io.BytesIO(b''))
        return R(b'{"timeline":[]}')
    orig = collect.urllib.request.urlopen; collect.urllib.request.urlopen = fake
    try:
        collect._G.update({'last': 0.0, 'fails': 0, 'down': False, 'start': None})
        assert collect.gdelt_json('http://x') == {'timeline': []} and calls['n'] == 3 and max(sleeps) >= 25
        calls['n'] = -100                                  # 계속 429
        collect._G.update({'last': 0.0, 'fails': 0, 'down': False, 'start': None})
        for _ in range(2):
            try: collect.gdelt_json('http://x')
            except RuntimeError: pass
        assert collect._G['down'] is True                   # 연속 실패 → 이번 실행에선 포기
        try: collect.gdelt_json('http://x'); assert False
        except RuntimeError as e: assert '건너뜀' in str(e)
    finally:
        collect.urllib.request.urlopen = orig; collect._sleep = __import__('time').sleep
        collect._G.update({'last': 0.0, 'fails': 0, 'down': False, 'start': None})
    print('ok gdelt_backoff')

def test_replay_no_leakage():
    import random, math, datetime
    random.seed(5); c = 2e4; pr = []; d0 = datetime.date(2025, 10, 1)
    for i in range(400):
        c *= math.exp(random.gauss(0, .03)); pr.append(((d0 + datetime.timedelta(i)).isoformat(), c))
    fng = {a: 50 + 20 * math.sin(i / 9) for i, (a, _) in enumerate(pr)}
    names = model.FEATURE_SETS['fng']
    full = model.replay(model.build_rows(pr, fng, {}), names, pr)
    k = 330
    cut = model.replay(model.build_rows(pr[:k], fng, {}), names, pr[:k])
    # 미래 데이터를 잘라내도 같은 날의 복기 전망이 똑같아야 함(= 미래 정보 미사용)
    m = {e['date']: e for e in full}
    for e in cut: assert m[e['date']]['p_up'] == e['p_up'] and m[e['date']]['lo'] == e['lo'] and m[e['date']]['hi'] == e['hi']
    assert full[-1]['actual'] is None and full[-8]['actual'] is not None
    print('ok replay_no_leakage')

if __name__ == '__main__':
    for n, f in list(globals().items()):
        if n.startswith('test_'): f()
    print('ALL PASS')
