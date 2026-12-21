"""사례 G8. G1 수출 사다리 북(USD 선도 6건, 1개월~2년)을 기업G(A급, PD 0.1%, 매출 2조원)로: 건별 합 vs 상계 집합

최단 만기 1개월 -> grid_dt = 1/24년. 거래·경로 구성은 G1과 같고 고객만 다르다 (등급 비교 G1·G8·G9).

보려는 것: PD·RW가 낮을 때 상계 차이의 비율.
- 기본내부등급법 RW(LGD 40%): PD 0.1%는 RW ≈ 0.10 + 0.066 M. 만기 기울기 / 절편이 0.66(기업E 0.32)으로 커서
  공분산 효과(짧은 거래 명목이 상계 집합 M을 끌어내림)가 신용 KVA에 비율로 더 크게 나타난다. t=0 대략 -7%.
- BA-CVA RW는 기업E와 같은 3%라 CVA 비율 차이(-8~-15%)는 G1과 같다. 신용 RW가 작아 CVA 비중이 합계의 약 1/3로 커진다.
- E/L 비중은 작다(합계의 약 7%).
예상: 합계 상계 집합 -5~-10%(신용 KVA -4~-8%, CVA KVA -8~-15%). 비율로는 G1(-3~-6%)보다 크게 과대, 절대 금액 차이는 G1보다 작다.
"""
from lab.portfolio.cases.g_export_ladder import LADDER, pick

CASE = {"id": "G8", "title": "G1 수출 사다리 북을 기업G(A급, PD 0.1%)로: 건별 합 vs 상계 집합", "kind": "compare",
        "client": "기업G", "trades": LADDER}
EXTRA = pick(LADDER)
