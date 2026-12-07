# btc-weekly — 비트코인 주간 시그널 (v1.0)

실시간 시세 · 최근 7일 호재/악재 뉴스 · 과거 사례 패턴 · 1주 전망을 보여주는 GitHub Pages 사이트예요.
GitHub Actions가 6시간마다 데이터를 모아 분석하고 결과(JSON)를 저장소에 커밋하면, 페이지가 그걸 읽어서 보여줘요. 서버가 필요 없어요.

## 구조
```
.github/workflows/update.yml   6시간마다 수집+분석+커밋 (수동 실행 가능)
scripts/collect.py             Coinbase 일봉, Fear&Greed, 뉴스 RSS, GDELT 수집 → data/ 누적
scripts/model.py               피처, 로지스틱 회귀, 워크포워드 검증, 뉴스 점수, 이벤트 스터디
scripts/run.py                 전체 실행 → docs/data/*.json
tests/test_all.py              합성 데이터 테스트(누수 방지, 검증기가 신호/무신호를 구분하는지 등)
docs/index.html                웹페이지 (Pages가 이 폴더를 서비스)
data/                          누적 아카이브(prices.csv, fng.csv, tone.csv, catvol.csv, news.jsonl)
```

## 모델이 하는 일
1. 매 날짜마다 "그날까지의 데이터만"으로 피처를 만들어요: 7/30/90일 수익률, 30일 변동성, 90일 고점 대비 낙폭, 공포탐욕지수와 7일 변화, (쌓이면) 뉴스 톤.
2. 7일 뒤 종가가 오늘보다 높은지를 L2 규제 로지스틱 회귀로 예측해요(표본이 적어서 규제를 강하게 걸었어요, λ=30).
3. **워크포워드 검증**: 과거 각 날짜에서 그 이전에 라벨이 확정된 데이터로만 학습해 예측하고, 단순 기준(항상 많았던 쪽 찍기)과 모멘텀과 비교해요. 일별 표본은 겹치므로 7일 간격 표본으로 유의확률을 따로 계산해요.
4. 검증을 통과하지 못하면 페이지가 "검증 미통과"를 크게 표시하고, 방향 대신 가격 범위(변동폭)를 참고하라고 안내해요.
5. 가격 범위는 최근 변동성으로 정규화한 과거 7일 수익률의 10/50/90% 분위수로 만들어요.
6. 뉴스는 키워드 사전으로 점수화(호재 +, 악재 −). 사례 패턴은 GDELT 분류별 뉴스량이 급증한 날을 이벤트로 보고, 그날 기사 톤이 평소보다 높으면 호재/낮으면 악재로 나눠 1/3/7일 뒤 수익률을 집계해요.

## 알려진 한계 (중요)
- 가격 예측력이 실제로 있다는 보장은 없어요. 대부분의 구간에서 검증을 통과하지 못할 수 있고, 그럴 때 페이지가 그렇게 말해요.
- 뉴스 이력은 RSS가 최근 것만, GDELT는 최근 3개월만 줘요. 그래서 뉴스 기반 피처와 사례 패턴은 **매일 쌓이는 만큼** 좋아져요(처음에는 표본 부족으로 표시돼요).
- 키워드 점수는 문맥을 못 읽어요. (v1.1에서 Claude API로 헤드라인 분류 검토)
- 이 환경에서는 외부 API에 접속할 수 없어서 수집 코드는 공식 문서 기준으로 작성하고 파서만 테스트했어요. 첫 Actions 실행 로그로 확인이 필요해요.

## 설치 순서
1. GitHub에서 새 저장소 `btc-weekly` 만들기 (Public 권장: 무료 Pages는 Public에서 동작).
2. 이 폴더의 파일을 올리기. `.github` 폴더는 숨김 폴더라 웹 업로드에서 빠지기 쉬워요.
   그럴 땐 저장소에서 **Add file → Create new file**, 파일 이름 칸에 `.github/workflows/update.yml`을 입력하고 내용을 붙여넣으세요.
3. Settings → Actions → General → Workflow permissions를 **Read and write permissions**로.
4. Settings → Pages → Branch `main`, 폴더 `/docs` → Save.
5. Actions 탭 → **update** → Run workflow. 로그에서 `[collect]` 줄로 어느 소스가 성공/실패했는지 확인.
6. 몇 분 뒤 `https://<계정>.github.io/btc-weekly/` 접속.

## 출처 표기 (필수)
Crypto Fear & Greed Index(alternative.me)는 데이터 옆에 출처 표기가 필요해서 페이지 하단에 넣어 뒀어요. 이 서비스를 alternative.me와 혼동시키는 이름·디자인은 쓰지 마세요.
