"""사례 5. USD 5·10년, JPY 15년 북에 JPY 30년이 마지막으로 들어올 때: 증분 vs 건별

같은 방향 북에 장기 거래가 들어오면 유효만기가 늘어 기존 거래의 CVA 자본도 늘어난다.
"""
CASE = {"id": "5", "title": "USD 5·10년, JPY 15년 북에 JPY 30년이 마지막으로 들어올 때: 증분 vs 건별", "kind": "incremental", "book": ['USD5', 'USD10', 'JPY15'], "new": 'JPY30'}
EXTRA = {}   # 이 사례에만 쓰는 거래: 이름 -> (설명, m -> Trade). common.TRADES와 이름이 겹치면 안 된다
