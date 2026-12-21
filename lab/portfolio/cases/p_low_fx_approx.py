"""사례 P3. P2와 같은 저환율기 USD 북을 환율 근사(ccs fx_at)로 둔 경우 + 신규 JPY 30년: P2와 비교

기존 거래 = ccs(오늘 시장, 잔존만기는 seasoned와 같음, fx_at = 체결일 환율, 외화 쿠폰 오늘 par, 원화 쿠폰 오늘 par).
  즉 원금 환율만 과거 값이고 쿠폰은 오늘 시장가다(이전 사례 2·3, B 계열의 근사, 외화 쿠폰만 2% 대신 시장 par).
보려는 것: 근사가 시가에서 금리분을 통째로 빼서 이전 결론(시가 경계 약 -6%)이 실제 체결 이력에서 달라지는지.
  P2와 P3의 거래별 v0 차이가 곧 금리분이다.
시가 추정: 근사 시가 = 환율분만 = 약 -352억 (원화 명목의 -7.1%). P2(실제) 약 -80억보다 약 270억 낮다.
예상: 증분이 건별보다 작다, -10~0%. P2(+0~+8%)와 방향이 갈린다.
이유: 시가 -7%면 승수 약 0.45로 기존 EAD가 작고, 신규 거래 가치가 기존 음의 시가에 흡수돼(RC·E/L 상계)
  유효만기 상향 효과를 넘는다. 사례 2(-303억, 2억달러 7년: 4.2 vs 4.7bp)와 같은 쪽이지만 기존 북이 짧아(5.2·6.5년) 폭은 작다.
  근사로는 "저환율기 북은 신규 증분을 줄인다"가 되지만 실제 체결 이력(P2)에서는 거의 반대가 된다고 본다.
"""
from lab.portfolio import common
from lab.portfolio.cases.p_high_fx import EXTRA as _P1


def _approx(m, ccy, notional, day, mat):
    """seasoned와 같은 잔존만기·원화 명목(체결일 환율), 쿠폰만 오늘 시장 par인 근사 거래."""
    s = common.seasoned(m, ccy, notional, day, mat)
    fx0 = next(l.notional for l in s.legs if l.ccy == "KRW") / notional
    return common.ccs(m, ccy, notional, s.maturity, fx_at=fx0, fgn_rate="market")


CASE = {"id": "P3", "title": "P2 북의 환율 근사 (원금만 체결 환율, 쿠폰 오늘 par) + 신규 JPY 30년: 증분 vs 건별",
        "kind": "incremental", "book": ["P_APX_USD10_2202", "P_APX_USD10_2306"], "new": "P_NEW_JPY30"}
EXTRA = {
    "P_APX_USD10_2202": ("근사: USD/KRW 잔존 5.2년 2억달러, 원금 환율 2022-02-15 값, 쿠폰 오늘 par",
                         lambda m: _approx(m, "USD", 2e8, "2022-02-15", 10)),
    "P_APX_USD10_2306": ("근사: USD/KRW 잔존 6.5년 2억달러, 원금 환율 2023-06-15 값, 쿠폰 오늘 par",
                         lambda m: _approx(m, "USD", 2e8, "2023-06-15", 10)),
    "P_NEW_JPY30": _P1["P_NEW_JPY30"],
}
