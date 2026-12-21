"""사례 2. 기존 거래가 당행에 음의 시가일 때 JPY 30년 신규: 증분 vs 건별

기존 거래의 음의 시가가 신규 거래 익스포저를 일부 흡수한다 (RC·승수는 통화쌍과 무관하게 상계 집합 가치 합으로).
"""
CASE = {"id": "2", "title": "기존 거래가 당행에 음의 시가일 때 JPY 30년 신규: 증분 vs 건별", "kind": "incremental", "book": ['OLD_USD7_LOSS'], "new": 'JPY30'}
EXTRA = {}   # 이 사례에만 쓰는 거래: 이름 -> (설명, m -> Trade). common.TRADES와 이름이 겹치면 안 된다
