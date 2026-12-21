"""사례 P7. P1(고환율기 USD 북 + 신규 JPY 30년)을 공사B(신용 RW 20% 고정, PD 0.07%)로: 증분 vs 건별

보려는 것: 시가가 크게 양인 북에서 고객 신용 RW가 있으면 증분 확대가 얼마나 희석되는지. P1과 같은 거래·같은 BA-CVA RW.
예상: 증분이 건별보다 크지만 비율은 P1의 약 1/3, +5~+25%. CVA KVA 차이(증분 - 건별)의 절대값은 P1과 거의 같다.
이유: BA-CVA는 공사A와 같은 RW·EAD·유효만기라 CVA 차이는 그대로다. 신용 KVA는 고정 RW라 유효만기 효과가 없고,
  북이 양의 시가라 상계 집합 RC가 선형(E[V_new])이 되어 신규 단독의 E[max(V_new, 0)]보다 작다 -> 신용 KVA 증분 < 건별(-10~-30%).
  E/L도 같은 이유로 증분 < 건별(PD가 공사A의 2.3배라 비중이 조금 크다). 건별 원가에서 신용 KVA 비중이 커서
  CVA 확대가 희석된다(A7·A8, C8과 같은 구조).
"""
from lab.portfolio.cases.p_high_fx import CASE as _C, EXTRA as _P1

CASE = {**_C, "id": "P7", "title": "P1을 공사B(신용 RW 20%)로: 고환율기 USD 북 + 신규 JPY 30년", "client": "공사B"}
EXTRA = dict(_P1)
