"""사례 4. 같은 방향 북에 반대 방향 USD 7년 추가: 증분 vs 건별

같은 통화쌍(USD/KRW) 헤징셋에서 유효명목이 상계되고 가치도 상쇄돼 증분이 음수다.
"""
CASE = {"id": "4", "title": "같은 방향 북에 반대 방향 USD 7년 추가: 증분 vs 건별", "kind": "incremental", "book": ['USD5', 'USD10', 'JPY15', 'JPY30'], "new": 'REV_USD7'}
EXTRA = {}   # 이 사례에만 쓰는 거래: 이름 -> (설명, m -> Trade). common.TRADES와 이름이 겹치면 안 된다
