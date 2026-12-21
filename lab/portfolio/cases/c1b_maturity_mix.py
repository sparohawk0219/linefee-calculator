"""사례 1b. 만기 차이가 큰 두 건만 (USD 5년 + JPY 30년): BA-CVA 유효만기 평균 효과

M x DF(M)이 오목이라 5년과 30년의 명목 가중 평균 만기로 묶으면 CVA 자본이 건별 합보다 크다.
"""
CASE = {"id": "1b", "title": "만기 차이가 큰 두 건만 (USD 5년 + JPY 30년): BA-CVA 유효만기 평균 효과", "kind": "compare", "trades": ['USD5', 'JPY30']}
EXTRA = {}   # 이 사례에만 쓰는 거래: 이름 -> (설명, m -> Trade). common.TRADES와 이름이 겹치면 안 된다
