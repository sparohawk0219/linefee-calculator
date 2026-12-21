"""사례 I10 (주관: 비서. I 에이전트 요청으로 추가). I1 북(보험사 롤오버 10건)을 담보차감률 6% 채권 VM(보험D_h6)으로: 건별 합 vs 상계 집합

보려는 것: h를 0 / 2% / 6%로 바꿀 때(I2 / I1 / I10) 건별 합과 상계 집합이 각각 어떻게 움직이는가.
- RC = h|V|라 건별 합은 h에 거의 비례해 늘어난다 (거래별 |V_i|의 합).
- 상계 집합 RC는 h|V 합|이라 북 안의 부호가 섞이면 덜 늘어난다.
예상: 상계 집합 / 건별 합 비율이 I1보다 작다 (RC 상쇄 이익이 h에 비례해 커짐). 부호는 I1과 같다.
"""
from lab.portfolio.cases.i_ladder_bond import BOOK, EXTRA as _I1

EXTRA = dict(_I1)

CASE = {"id": "I10", "title": "I1 북을 채권 VM 담보차감 6%(보험D_h6)로: 건별 합 vs 상계 집합", "kind": "compare",
        "client": "보험D_h6", "trades": BOOK}
