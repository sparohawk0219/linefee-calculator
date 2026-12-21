"""사례 C5. USD만 있는 북(USD5·USD10)에 반대 방향 JPY 7년 (1억달러 상당 엔화): 다른 통화쌍 반대 방향

보려는 것: 반대 방향이라도 통화쌍이 다르면 SA-CCR AddOn 상계가 없다(통화쌍별 헤징셋, 별표3). JPY/KRW 헤징셋이 새로 생겨
4% x 명목만큼 AddOn이 그대로 더해진다. 상쇄는 가치 쪽(USD/KRW와 JPY/KRW가 원화 대비 같이 움직임)에서만: RC·승수와 E/L.
t=0은 시장가라 가치 0 근처, 승수 1이므로 t=0 EAD는 건별 합과 같고 이득은 미래 시점 RC 상쇄에서만 나온다.
명목은 1억달러 x USD 환율 / JPY 환율로 C4와 원화 크기를 맞춘다. 유효만기는 C4처럼 7년 그대로.
예상: 증분은 C4(음수)보다 훨씬 크고 양수(0~+1bp). 건별보다는 작다(가치 상관 덕). 즉 다른 통화쌍 반대 방향은 CVA·EAD 관점에서
헤지로 인정되지 않아 증분이 음수가 되기 어렵다.
"""
from lab.portfolio.common import ccs

CASE = {"id": "C5", "title": "USD 북(5·10년) + 반대 방향 JPY 7년 (1억달러 상당): 다른 통화쌍", "kind": "incremental",
        "book": ['USD5', 'USD10'], "new": 'C_REV_JPY7'}
EXTRA = {"C_REV_JPY7": ("반대 방향 JPY/KRW 7년, 1억달러 상당 엔화: 당행 원화 지급 / JPY 수취",
                        lambda m: ccs(m, "JPY", 1e8 * m.spot_quote["USD"] / m.spot_quote["JPY"], 7, recv_krw=False))}
