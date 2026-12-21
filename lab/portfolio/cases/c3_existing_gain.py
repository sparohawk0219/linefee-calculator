"""사례 3. 기존 거래가 당행에 양의 시가일 때 JPY 30년 신규: 증분 vs 건별

기존 거래의 큰 EAD(RC)에 장기 신규 거래로 늘어난 유효만기가 곱해져 증분이 건별보다 크다.
"""
CASE = {"id": "3", "title": "기존 거래가 당행에 양의 시가일 때 JPY 30년 신규: 증분 vs 건별", "kind": "incremental", "book": ['OLD_USD7_GAIN'], "new": 'JPY30'}
EXTRA = {}   # 이 사례에만 쓰는 거래: 이름 -> (설명, m -> Trade). common.TRADES와 이름이 겹치면 안 된다
