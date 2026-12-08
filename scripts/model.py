"""분석 모델: 피처 → 로지스틱 회귀(IRLS) → 워크포워드 검증 → 1주 예측, 뉴스 점수, 이벤트 스터디.
표준 라이브러리만 사용. 모든 피처는 '그 날짜까지의 데이터'만 쓰도록 만들었어요(미래 누수 방지)."""
import math, re, statistics
from datetime import date, timedelta

H = 7  # 예측 기간(일)

def d2o(s): return date.fromisoformat(s).toordinal()
def o2d(o): return date.fromordinal(o).isoformat()

# ---------------------------------------------------------------- 피처
FEATURE_SETS = {
    'mom':  ['r7', 'r30', 'r90', 'vol30', 'dd90'],
    'fng':  ['r7', 'r30', 'r90', 'vol30', 'dd90', 'fng', 'dfng7'],
    'news': ['r7', 'r30', 'r90', 'vol30', 'dd90', 'fng', 'dfng7', 'tone7'],
}

def _ffill(series, ordinal, maxgap=5):
    """series: {ordinal: value}. 그 날짜 또는 직전 maxgap일 내 값."""
    for k in range(maxgap + 1):
        v = series.get(ordinal - k)
        if v is not None: return v
    return None

def build_rows(prices, fng=None, tone=None):
    """prices: [(date_str, close)] 오름차순, 완결된 일봉만. fng/tone: {date_str: value}.
    반환: [{date,i,f:{...},y,fwd}] — y/fwd는 H일 뒤 값이 있을 때만."""
    fng = {d2o(k): v for k, v in (fng or {}).items()}
    tone = {d2o(k): v for k, v in (tone or {}).items()}
    dates = [p[0] for p in prices]; c = [p[1] for p in prices]
    rows = []
    for i in range(90, len(c)):
        o = d2o(dates[i])
        lr = [math.log(c[k] / c[k - 1]) for k in range(i - 29, i + 1)]
        f = {'r7': math.log(c[i] / c[i - 7]), 'r30': math.log(c[i] / c[i - 30]), 'r90': math.log(c[i] / c[i - 90]),
             'vol30': statistics.pstdev(lr), 'dd90': c[i] / max(c[i - 89:i + 1]) - 1}
        g = _ffill(fng, o); g7 = _ffill(fng, o - 7)
        f['fng'] = g / 100 if g is not None else None
        f['dfng7'] = (g - g7) / 100 if (g is not None and g7 is not None) else None
        tv = [tone[o - k] for k in range(7) if (o - k) in tone]
        f['tone7'] = sum(tv) / len(tv) if len(tv) >= 5 else None
        r = {'date': dates[i], 'i': i, 'f': f, 'y': None, 'fwd': None}
        if i + H < len(c):
            r['fwd'] = math.log(c[i + H] / c[i]); r['y'] = 1 if c[i + H] > c[i] else 0
        rows.append(r)
    return rows

def usable(rows, names, need_label=True):
    return [r for r in rows if all(r['f'][n] is not None for n in names) and (r['y'] is not None or not need_label)]

# ---------------------------------------------------------------- 로지스틱 회귀 (IRLS, L2)
def _solve(A, b):
    n = len(b); M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        pv = M[c][c] or 1e-12
        for r in range(c + 1, n):
            fct = M[r][c] / pv
            if fct:
                for k in range(c, n + 1): M[r][k] -= fct * M[c][k]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (M[i][n] - sum(M[i][k] * x[k] for k in range(i + 1, n))) / (M[i][i] or 1e-12)
    return x

def _sig(z): return 1 / (1 + math.exp(-max(-30, min(30, z))))

def fit_logit(X, y, lam=3.0, iters=30):
    n, k = len(X), len(X[0])
    mu = [sum(r[j] for r in X) / n for j in range(k)]
    sd = [(sum((r[j] - mu[j]) ** 2 for r in X) / n) ** .5 or 1.0 for j in range(k)]
    Z = [[1.0] + [(r[j] - mu[j]) / sd[j] for j in range(k)] for r in X]
    w = [0.0] * (k + 1)
    for _ in range(iters):
        g = [0.0] * (k + 1); Hm = [[0.0] * (k + 1) for _ in range(k + 1)]
        for zi, yi in zip(Z, y):
            p = _sig(sum(a * b for a, b in zip(w, zi))); wt = p * (1 - p) + 1e-6; e = p - yi
            for a in range(k + 1):
                g[a] += e * zi[a]; wa = wt * zi[a]
                for b in range(a, k + 1): Hm[a][b] += wa * zi[b]
        for a in range(k + 1):
            for b in range(a): Hm[a][b] = Hm[b][a]
        for a in range(1, k + 1): Hm[a][a] += lam; g[a] += lam * w[a]
        dlt = _solve(Hm, g)
        w = [a - b for a, b in zip(w, dlt)]
        if max(abs(d) for d in dlt) < 1e-7: break
    return {'w': w, 'mu': mu, 'sd': sd}

def predict_p(m, x):
    z = m['w'][0] + sum(m['w'][j + 1] * (x[j] - m['mu'][j]) / m['sd'][j] for j in range(len(x)))
    return _sig(z)

# ---------------------------------------------------------------- 워크포워드 검증
def walk_forward(rows, names, lam=30.0, min_train=150, step=7):
    """각 테스트일 t: t-H 이하(=라벨이 t 이전에 확정된) 행으로만 학습. step일마다 재학습."""
    R = usable(rows, names)
    preds, model, last_fit = [], None, -999
    for t in range(min_train + H, len(R)):
        if t - last_fit >= step or model is None:
            tr = [r for r in R[:t] if r['i'] + H <= R[t]['i']]
            if len(tr) < min_train: continue
            model = fit_logit([[r['f'][n] for n in names] for r in tr], [r['y'] for r in tr], lam)
            base = sum(r['y'] for r in tr) / len(tr); last_fit = t
        x = [R[t]['f'][n] for n in names]
        preds.append({'date': R[t]['date'], 'p': predict_p(model, x), 'base': base, 'y': R[t]['y'],
                      'mom': 0.55 if R[t]['f']['r7'] > 0 else 0.45})
    return preds

def replay(rows, names, prices, lam=30.0, min_train=150):
    """복기: 날짜 t마다 "그날까지의 데이터만"으로 predict_now와 똑같은 방식(같은 모델·같은 범위 계산)으로 예측을 다시 만들고,
    7일 뒤 실제 종가와 비교. prices=[(date,close)] 오름차순(rows와 같은 것). 7일이 아직 안 지난 날은 actual=None."""
    R = [r for r in rows if all(r['f'][n] is not None for n in names)]
    out, cache, last_fit = [], None, None
    for r in R:
        tr = [q for q in R if q['y'] is not None and q['i'] + H <= r['i']]
        if len(tr) < min_train: continue
        m = fit_logit([[q['f'][n] for n in names] for q in tr], [q['y'] for q in tr], lam)
        p = predict_p(m, [r['f'][n] for n in names])
        zs = sorted(q['fwd'] / (q['f']['vol30'] * math.sqrt(H)) for q in tr if q['f']['vol30'] > 0)
        qf = lambda a: zs[min(len(zs) - 1, max(0, int(a * (len(zs) - 1))))]
        sv = r['f']['vol30'] * math.sqrt(H)
        c0 = prices[r['i']][1]
        lo, mid, hi = (c0 * math.exp(qf(a) * sv) for a in (.10, .50, .90))
        e = {'date': r['date'], 'close': round(c0, 2), 'p_up': round(p, 4),
             'lo': round(lo, 2), 'mid': round(mid, 2), 'hi': round(hi, 2), 'actual': None}
        if r['i'] + H < len(prices):
            a = prices[r['i'] + H][1]
            e.update(actual=round(a, 2), actual_date=prices[r['i'] + H][0],
                     up=a > c0, hit=((p > .5) == (a > c0)), in_range=bool(lo <= a <= hi))
        out.append(e)
    return out

def _brier(ps, ys): return sum((p - y) ** 2 for p, y in zip(ps, ys)) / len(ys)

def _norm_sf(z): return 0.5 * math.erfc(z / math.sqrt(2))

def score(preds):
    """모델 vs 베이스라인(학습기간 상승 비율 고정) vs 모멘텀. 일간 표본은 서로 겹치므로 주간(비겹침) 표본도 함께."""
    n = len(preds)
    if n < 30: return {'n': n, 'enough': False}
    ys = [q['y'] for q in preds]
    acc = lambda ps: sum((p > .5) == (y == 1) for p, y in zip(ps, ys)) / n
    out = {'n': n, 'enough': True, 'from': preds[0]['date'], 'to': preds[-1]['date'],
           'acc_model': acc([q['p'] for q in preds]), 'acc_base': acc([q['base'] for q in preds]),
           'acc_mom': acc([q['mom'] for q in preds]),
           'brier_model': _brier([q['p'] for q in preds], ys), 'brier_base': _brier([q['base'] for q in preds], ys),
           'brier_mom': _brier([q['mom'] for q in preds], ys), 'up_rate': sum(ys) / n}
    wk = preds[::-1][::7][::-1]; nw = len(wk)
    aw = sum((q['p'] > .5) == (q['y'] == 1) for q in wk) / nw
    nullp = max(out['up_rate'], 1 - out['up_rate'])  # 항상 같은 쪽만 찍었을 때 정확도
    z = (aw - nullp) / math.sqrt(nullp * (1 - nullp) / nw) if nw else 0
    out.update({'n_weekly': nw, 'acc_weekly': aw, 'null_acc': nullp, 'p_value': _norm_sf(z)})
    out['skill'] = bool(out['brier_model'] < out['brier_base'] and out['p_value'] < 0.1)
    return out

def calibration(preds):
    edges = [0, .40, .45, .50, .55, .60, 1.01]; res = []
    for a, b in zip(edges, edges[1:]):
        g = [q for q in preds if a <= q['p'] < b]
        res.append({'lo': a, 'hi': min(b, 1), 'n': len(g),
                    'pred': sum(q['p'] for q in g) / len(g) if g else None,
                    'real': sum(q['y'] for q in g) / len(g) if g else None})
    return res

# ---------------------------------------------------------------- 현재 예측
def predict_now(rows, names, lam=30.0, closes_last=None):
    R = usable(rows, names)
    if len(R) < 120: return None
    m = fit_logit([[r['f'][n] for n in names] for r in R], [r['y'] for r in R], lam)
    cur = [r for r in rows if all(r['f'][n] is not None for n in names)][-1]
    p = predict_p(m, [cur['f'][n] for n in names])
    zs = sorted(r['fwd'] / (r['f']['vol30'] * math.sqrt(H)) for r in R if r['f']['vol30'] > 0)
    q = lambda a: zs[min(len(zs) - 1, max(0, int(a * (len(zs) - 1))))]
    s = cur['f']['vol30'] * math.sqrt(H)
    rng = {'lo': math.exp(q(.10) * s) - 1, 'mid': math.exp(q(.50) * s) - 1, 'hi': math.exp(q(.90) * s) - 1}
    contrib = []
    for j, n in enumerate(names):
        zv = (cur['f'][n] - m['mu'][j]) / m['sd'][j]
        contrib.append({'name': n, 'value': cur['f'][n], 'z': zv, 'effect': m['w'][j + 1] * zv})
    return {'asof': cur['date'], 'p_up': p, 'range': rng, 'vol_week': s, 'features': names, 'contrib': contrib,
            'n_train': len(R)}

# ---------------------------------------------------------------- 뉴스 점수 (키워드 사전)
LEX = [  # (정규식, 점수, 분류)
    (r'\betf\b.*\b(approv|inflow|launch|record)', 2, 'ETF'), (r'\binflows?\b', 1, 'ETF'),
    (r'\boutflows?\b', -1, 'ETF'), (r'\betf\b.*\b(reject|delay|denied)', -2, 'ETF'),
    (r'\b(institution|corporate|treasury|reserve)\b', 1, '기관·기업'), (r'\b(buys?|bought|adds?|accumulat)', 1, '기관·기업'),
    (r'\b(sells?|sold|dump|offload)', -1, '기관·기업'),
    (r'\brate cuts?\b|\bcuts? rates?\b|\bdovish\b|\beasing\b', 2, '금리·매크로'),
    (r'\brate hikes?\b|\bhikes? rates?\b|\bhawkish\b|\btighten', -2, '금리·매크로'),
    (r'\binflation\b.*\b(cool|fall|ease)', 1, '금리·매크로'), (r'\btariff', -1, '금리·매크로'),
    (r'\b(ban|bans|banned|crackdown|prohibit)', -2, '규제'), (r'\b(sues?|lawsuit|charged|indict|fine[sd]?)\b', -2, '규제'),
    (r'\b(approv|legaliz|clarity|framework|friendly)', 1, '규제'), (r'\bstrategic (bitcoin )?reserve\b', 2, '규제'),
    (r'\b(hack|hacked|exploit|stolen|theft|breach|rug ?pull)', -2, '해킹·사고'), (r'\b(bankrupt|insolven|collapse|default)', -2, '해킹·사고'),
    (r'\b(liquidat\w*)\b', -1, '청산·변동'), (r'\b(crash|plunge|tumble|slump|sink|selloff|sell-off|tank)', -2, '청산·변동'),
    (r'\b(surge|soar|rall(y|ies)|jump|spike|rebound)', 2, '청산·변동'), (r'\b(all-time high|record high|ath)\b', 2, '청산·변동'),
    (r'\b(adopt|adoption|partnership|integrat)', 1, '채택'), (r'\bhalving\b', 1, '채택'),
    (r'\b(bullish|optimis)', 1, '심리'), (r'\b(bearish|pessimis|fear|panic|warn)', -1, '심리'),
]
_LEX = [(re.compile(p, re.I), w, c) for p, w, c in LEX]

def score_headline(title):
    s, cats = 0, []
    t = title or ''
    for rx, w, c in _LEX:
        if rx.search(t):
            s += w
            if c not in cats: cats.append(c)
    s = max(-4, min(4, s))
    return {'score': s, 'label': 'bull' if s >= 1 else ('bear' if s <= -1 else 'neutral'), 'cats': cats}

def summarize_news(items, today, top=8):
    """items: [{ts(ISO), source, title, url}]. 최근 7일 vs 직전 7일."""
    t0 = d2o(today)
    def day(it): return d2o(it['ts'][:10])
    cur = [it for it in items if t0 - 6 <= day(it) <= t0]
    prev = [it for it in items if t0 - 13 <= day(it) <= t0 - 7]
    def tag(lst): 
        out = []
        for it in lst:
            sc = score_headline(it['title']); out.append({**it, **sc})
        return out
    c, p = tag(cur), tag(prev)
    def idx(lst):
        b = sum(1 for x in lst if x['label'] == 'bull'); r = sum(1 for x in lst if x['label'] == 'bear')
        return (b - r) / (b + r) if (b + r) else None
    key = lambda x: (abs(x['score']), x['ts'])
    bulls = sorted([x for x in c if x['label'] == 'bull'], key=key, reverse=True)[:top]
    bears = sorted([x for x in c if x['label'] == 'bear'], key=key, reverse=True)[:top]
    cats = {}
    for x in c:
        for cc in x['cats']:
            d = cats.setdefault(cc, {'bull': 0, 'bear': 0}); 
            if x['label'] in d: d[x['label']] += 1
    return {'n_week': len(c), 'n_prev': len(p), 'bull': sum(x['label'] == 'bull' for x in c), 'bear': sum(x['label'] == 'bear' for x in c),
            'index': idx(c), 'index_prev': idx(p), 'bulls': bulls, 'bears': bears, 'cats': cats}

# ---------------------------------------------------------------- 이벤트 스터디
def event_study(catvol, cattone, prices, z_thr=1.5, win=30):
    """catvol/cattone: {cat: {date: value}}. 뉴스량이 직전 win일 평균 대비 z_thr 이상 급증한 날 = 이벤트.
    방향: 그날 톤이 직전 평균보다 낮으면 악재, 높으면 호재. 이벤트 후 1/3/7일 수익률을 전체 평균과 비교."""
    pm = {d2o(d): c for d, c in prices}
    ks = (1, 3, 7)
    def fwd(o, k):
        a, b = pm.get(o), pm.get(o + k)
        return math.log(b / a) if a and b else None
    allret = {k: [x for o in pm for x in [fwd(o, k)] if x is not None] for k in ks}
    base = {k: (sum(v) / len(v) if v else 0) for k, v in allret.items()}
    out = []
    for cat, vol in catvol.items():
        days = sorted(d2o(d) for d in vol)
        tn = {d2o(d): v for d, v in (cattone.get(cat) or {}).items()}
        ev = {'bull': [], 'bear': []}
        for o in days:
            prior = [vol[o2d(x)] for x in range(o - win, o) if o2d(x) in vol]
            if len(prior) < 14: continue
            mu = sum(prior) / len(prior); sd = statistics.pstdev(prior) or 1
            if (vol[o2d(o)] - mu) / sd < z_thr: continue
            tp = [tn[x] for x in range(o - win, o) if x in tn]
            if o not in tn or len(tp) < 10: continue
            ev['bear' if tn[o] < sum(tp) / len(tp) else 'bull'].append(o)
        for dr, os_ in ev.items():
            row = {'cat': cat, 'dir': dr, 'n': len(os_), 'dates': [o2d(o) for o in os_[-5:]]}
            for k in ks:
                v = [x for o in os_ for x in [fwd(o, k)] if x is not None]
                row[f'm{k}'] = (sum(v) / len(v)) if v else None
                row[f'x{k}'] = (sum(v) / len(v) - base[k]) if v else None
                row[f'w{k}'] = (sum(1 for x in v if x > 0) / len(v)) if v else None
                row[f'n{k}'] = len(v)
            out.append(row)
    return {'base': {f'm{k}': base[k] for k in ks}, 'rows': out}
