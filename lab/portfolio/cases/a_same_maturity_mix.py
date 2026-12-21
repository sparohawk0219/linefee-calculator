"""사례 A3. 만기 하나에 집중, 통화만 섞기 (USD 10년 1억달러 + JPY 10년 150억엔): 건별 합 vs 상계 집합

보려는 것: 유효만기 효과를 없앤 상태(두 거래 만기 같음)에서 통화를 섞어 얻는 상계 효과만의 크기.
  두 거래 원화 명목이 비슷하다(약 1,330억원, 1,230억원).
예상: 상계 집합이 건별 합보다 작다, -1~-4%.
이유: 만기가 같으면 유효만기 평균이 각 거래 만기와 같아 BA-CVA 오목성 차이가 없다. 통화쌍이 달라
  AddOn 상계는 없고 RC(V 합의 양(+) 부분)와 승수에서만 줄어든다. 당행이 두 통화 모두 지급하므로
  원화 약세·강세에 두 거래 가치가 같이 움직여(USD/KRW와 JPY/KRW 양의 상관) 상계가 적다.
  같은 통화로 묶으면(USD 10년 2건) 정확히 건별 합과 같으므로 이 사례의 감소분이 '통화 분산'의 몫이다.
"""
from lab.portfolio.cases.a_long_ladder import EXTRA as _LADDER
from lab.portfolio.common import ccs

CASE = {"id": "A3", "title": "만기 10년 집중, 통화만 섞기 (USD 1억달러 + JPY 150억엔): 건별 합 vs 상계 집합", "kind": "compare",
        "trades": ["A_USD10S", "A_JPY10"]}
EXTRA = {
    "A_USD10S": _LADDER["A_USD10S"],   # A2와 같은 함수 객체 (이름 겹침 검사 통과)
    "A_JPY10": ("JPY/KRW 10년 150억엔 (신규, 시장가)", lambda m: ccs(m, "JPY", 1.5e10, 10)),
}
