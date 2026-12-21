"""사례 I8. 반대 방향: I1 북 + 신규 USD 3년 2억달러 당행 원화 수취 / 외화 지급(보험사 해외채 매각에 따른 헤지 축소), 채권 VM 보험D: 증분 vs 건별

보려는 것: 채권 VM에서도 반대 방향 거래가 상계 집합 원가를 크게 줄이는가, 건별 대비 몇 배인가.
- AddOn: USD 헤징셋 유효명목이 2억 x 0.3만큼 줄어 증분 AddOn ~ -건별 AddOn.
- 유효만기: 조정명목 가중치는 방향과 무관하게 더해져, 3년(< 북 3.8년)이 북 M을 약 3.7년으로 낮춘다 -> 북 전체 f(M)·RW 하락 (건별의 -10~-20% 추가).
- RC: V_new가 북 V 합과 반대로 움직여 h|V 합|을 줄인다 (-h|V_new| 근처). E/L: 10영업일 변화 표준편차 감소 ~ -건별 E/L.
예상: 증분이 크게 음수다, 건별의 -0.9 ~ -1.3배. 담보가 있어도 반대 방향 상쇄는 AddOn 상계로 그대로 남는다(금액은 무담보보다 작다).
"""
from lab.portfolio.cases.i_ladder_bond import BOOK, EXTRA as _I1
from lab.portfolio.common import ccs

NEW = {"I_REV_U3": ("반대 방향 USD/KRW 3년 2억달러, 오늘 시장가: 당행 원화 수취 / USD 지급 (외화 쿠폰 시장 par)",
                    lambda m: ccs(m, "USD", 2e8, 3, recv_krw=True, fgn_rate="market"))}
EXTRA = {**_I1, **NEW}

CASE = {"id": "I8", "title": "I1 북 + 반대 방향 USD 3년 2억달러, 채권 VM(보험D): 증분 vs 건별", "kind": "incremental",
        "client": "보험D", "book": BOOK, "new": "I_REV_U3"}
