"""사례 I5. I4와 같은 북 + 신규 USD 5년 3억달러를 현금 VM 보험D현금(h = 0)으로: 증분 vs 건별

보려는 것: h가 신규 거래 가격(증분·건별)을 얼마나 바꾸는지. I4와 같은 경로.
- RC = 0이라 EAD는 AddOn 합(같은 부호) -> EAD 증분 = 건별 정확히. 남는 차이는 유효만기 접선 효과(CVA +0.5~+3%)뿐.
- E/L은 h와 무관해 I4와 같다.
예상: 증분이 건별보다 조금 크다, 0~+3%. 건별 bp는 I4보다 10~20% 작다(신규 거래의 RC h|V| 몫이 빠짐).
  h 2%의 영향은 '건별 수준'에 주로 있고 '증분 - 건별' 차이에는 작다.
"""
from lab.portfolio.cases.i_new5_bond import EXTRA as _I4, CASE as _C4

EXTRA = dict(_I4)

CASE = {"id": "I5", "title": "I1 북 + 신규 USD 5년 3억달러, 현금 VM(보험D현금): 증분 vs 건별", "kind": "incremental",
        "client": "보험D현금", "book": _C4["book"], "new": _C4["new"]}
