"""수집 → 분석 → docs/data/*.json 생성. `python scripts/run.py` (수집 포함), `--offline` (저장된 data/만 사용)."""
import json, os, sys, math
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(__file__))
import collect, model

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'data')

def dump(name, obj):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, name), 'w', encoding='utf-8') as f: json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))

def load_archives():
    pr = {r['date']: float(r['close']) for r in collect.read_csv('prices.csv')}
    fng = {r['date']: float(r['value']) for r in collect.read_csv('fng.csv')}
    tone = {r['date']: float(r['value']) for r in collect.read_csv('tone.csv')}
    catvol, cattone = {}, {}
    for r in collect.read_csv('catvol.csv'):
        catvol.setdefault(r['cat'], {})[r['date']] = float(r['vol'])
        if r['tone'] != '': cattone.setdefault(r['cat'], {})[r['date']] = float(r['tone'])
    return pr, fng, tone, catvol, cattone, collect.read_jsonl('news.jsonl')

def analyze(pr, fng, tone, catvol, cattone, news, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.date().isoformat()
    prices = [(d, c) for d, c in sorted(pr.items()) if d < today]   # 오늘(진행 중) 봉 제외
    if len(prices) < 200: raise SystemExit(f'가격 데이터가 부족해요({len(prices)}일). 기존 결과를 유지합니다.')
    rows = model.build_rows(prices, fng, tone)
    LAM = 30.0
    sets = {}
    for name in ('mom', 'fng', 'news'):
        names = model.FEATURE_SETS[name]
        n_ok = len(model.usable(rows, names))
        if n_ok < 150 + model.H + 40: sets[name] = {'n': 0, 'enough': False, 'usable_rows': n_ok}; continue
        preds = model.walk_forward(rows, names, LAM)
        sc = model.score(preds); sc['usable_rows'] = n_ok
        if name == 'fng': sc['calibration'] = model.calibration(preds); wf = preds
        sets[name] = sc
    main = 'fng' if sets['fng'].get('enough') else 'mom'
    if main == 'mom': wf = model.walk_forward(rows, model.FEATURE_SETS['mom'], LAM)
    pred = model.predict_now(rows, model.FEATURE_SETS[main], LAM)
    last_close = prices[-1][1]
    if pred:
        pred['asof_close'] = last_close
        pred['price_range'] = {k: last_close * (1 + v) for k, v in pred['range'].items()}
    nsum = model.summarize_news(news, today)
    ev = model.event_study(catvol, cattone, prices)
    summary = {
        'generated': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'asof': prices[-1][0], 'close': last_close,
        'prediction': pred, 'model': {'set': main, 'lambda': LAM, 'horizon_days': model.H, 'features': model.FEATURE_SETS[main]},
        'backtest': {'sets': sets, 'main': main},
        'data': {'prices': len(prices), 'fng': len(fng), 'tone_days': len(tone), 'news_items': len(news),
                 'news_since': news[0]['ts'][:10] if news else None, 'cat_days': sum(len(v) for v in catvol.values())},
    }
    rp = model.replay(rows, model.FEATURE_SETS[main], prices, LAM)
    hist = {'replay': rp, 'replay_set': main, 'prices': prices[-150:], 'p_up': [[q['date'], round(q['p'], 4)] for q in wf[-120:]]}
    return summary, nsum, ev, hist

def long_series(pr):
    """차트용: prices_long.csv + 분석용 prices(최근값 우선) 합쳐 [[날짜, 종가], ...]"""
    d = {r['date']: float(r['close']) for r in collect.read_csv('prices_long.csv')}
    for k, v in pr.items(): d[k] = v
    return {'prices': [[k, round(v, 2)] for k, v in sorted(d.items())]}

def main():
    offline = '--offline' in sys.argv
    if not offline:
        collect.update_prices(); collect.update_long(); collect.update_fng(); collect.update_news(); collect.update_gdelt_series()
    pr, fng, tone, catvol, cattone, news = load_archives()
    summary, nsum, ev, hist = analyze(pr, fng, tone, catvol, cattone, news)
    dump('long.json', long_series(pr)); dump('summary.json', summary); dump('news.json', nsum); dump('events.json', ev); dump('history.json', hist)
    print('완료:', summary['asof'], 'p_up=', summary['prediction'] and round(summary['prediction']['p_up'], 3))

if __name__ == '__main__': main()
