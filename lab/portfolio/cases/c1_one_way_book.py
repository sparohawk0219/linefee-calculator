"""사례 1. 같은 방향 신규 4건 북: 건별 합 vs 상계 집합

통화쌍이 다르면 add-on 상계가 없고 시장가 거래라 t=0 EAD가 건별 합과 같다. E/L만 줄고 BA-CVA는 유효만기 평균으로 늘어난다.
"""
CASE = {"id": "1", "title": "같은 방향 신규 4건 북: 건별 합 vs 상계 집합", "kind": "compare", "trades": ['USD5', 'USD10', 'JPY15', 'JPY30']}
EXTRA = {}   # 이 사례에만 쓰는 거래: 이름 -> (설명, m -> Trade). common.TRADES와 이름이 겹치면 안 된다
