"""사례 A5. 규모: 장기 거래 한 건이 북을 지배할 때 (USD 5년 1억달러 + JPY 30년 500억엔): 건별 합 vs 상계 집합

보려는 것: 사례 1b(USD 5년 3억달러 + JPY 30년 100억엔, 단기가 명목의 약 80%, +9.0%)와 만기는 같고
  명목 비중만 뒤집었을 때(장기가 원화 명목의 약 76%) 유효만기 평균 효과가 얼마나 줄어드나.
예상: 상계 집합이 건별 합보다 +2~5% 크다. 1b의 절반 이하.
이유: 명목 가중 평균 M이 지배하는 장기 거래 만기(30년) 가까이 붙어 장기 거래 EAD에 곱하는 M x DF(M)이
  거의 그대로이고, 작은 단기 거래 EAD만 긴 M을 얻는다. 정적 계산으로 장기 비중 0.17이면 +17%,
  0.76이면 +9%, 0.9이면 +4%다. 게다가 5년 뒤 단기 거래가 끝나면 차이가 사라지는데, 장기 지배 북의
  CVA KVA는 그 뒤 25년 동안의 장기 거래 몫이 크므로 비율이 더 희석된다.
"""
from lab.portfolio.cases.a_short_ladder import EXTRA as _SHORT
from lab.portfolio.common import ccs

CASE = {"id": "A5", "title": "규모: JPY 30년 500억엔이 지배하는 북 + USD 5년 1억달러: 건별 합 vs 상계 집합", "kind": "compare",
        "trades": ["A_USD5S", "A_JPY30L"]}
EXTRA = {
    "A_USD5S": _SHORT["A_USD5S"],   # A1과 같은 함수 객체 (이름 겹침 검사 통과)
    "A_JPY30L": ("JPY/KRW 30년 500억엔 (신규, 시장가, 대형)", lambda m: ccs(m, "JPY", 5e10, 30)),
}
