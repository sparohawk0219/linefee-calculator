"""사례 I4. I1 북(3·5·10년 사다리) + 신규 USD 5년 3억달러(오늘 시장가, 당행 외화 수취), 채권 VM 보험D: 증분 vs 건별

보려는 것: 보험사가 북에 새 5년 헤지를 더할 때 상계 집합 증분이 건별 단독 원가와 얼마나 다른가.
- CVA: 북 유효만기(약 3.8년)보다 긴 5년을 더하면 북 전체 M이 오른다. 선형 근사로 증분 = E_new x [f(M_b) + f'(M_b)(5 - M_b)]
  >= E_new x f(5) (f = M x DF(M) 오목, 접선이 위). 다만 M_b가 5년과 가까워 차이는 +1% 안팎.
- 신용: 기본내부등급법 RW가 5년 이하에서 M에 선형이라 증분 ~ 건별 (상한 5년에 걸리지 않는 한).
- RC: 북 V 합이 크게 음인 동안 h(|V 합 + V_new| - |V 합|)의 기대값은 0 근처로 건별 h E|V_new|보다 작다.
  시간이 지나 V 합이 확산되면 같은 방향이라 V_new와 같이 움직여 건별에 가까워진다.
- E/L: 같은 방향 환율 노출이 더해져 증분 ~ 건별 (-0~-5%).
예상: 증분이 건별과 거의 같다, 건별 대비 -5% ~ +3%. 같은 방향 신규에서 채권 VM 상계 집합은 건별 가격을 거의 바꾸지 않는다.
"""
from lab.portfolio.cases.i_ladder_bond import BOOK, EXTRA as _I1
from lab.portfolio.common import ccs

NEW = {"I_NEW_U5": ("신규 USD/KRW 5년 3억달러, 오늘 시장가 (당행 외화 수취 / 원화 지급, 외화 쿠폰 시장 par)",
                    lambda m: ccs(m, "USD", 3e8, 5, recv_krw=False, fgn_rate="market"))}
EXTRA = {**_I1, **NEW}

CASE = {"id": "I4", "title": "I1 북 + 신규 USD 5년 3억달러, 채권 VM(보험D): 증분 vs 건별", "kind": "incremental",
        "client": "보험D", "book": BOOK, "new": "I_NEW_U5"}
