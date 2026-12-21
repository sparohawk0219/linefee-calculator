"""케이스 풀 공통: 가상 고객·딜러, 거래 만드는 함수, 거래 목록.

가상 공사 A: 해외에서 여러 통화로 장기 조달하는 공공기관 (신용 RW 0%, BA-CVA 공공 투자등급, PD 0.03%, LGD 60%, CSA 없음).
거래 방향: 공사가 외화채를 발행해 받은 외화를 원화로 바꾸는 스왑 = 당행 원화 수취 / 외화 지급 (반대 방향 거래는 따로 표시).
헤지: 가상 딜러 (VM+IM). 딜러 쪽 비용·FVA·운영위험은 상계 효과가 없어 건별과 같다 (netting.py).
새 거래가 필요한 사례는 그 사례 파일의 EXTRA에 (설명, 만드는 함수)로 넣는다.
"""
from linefee.pricing import market_hedge, par_client
from linefee.trade import BA_CVA_RW, CSA, Counterparty, Leg, Trade, build_deal

PUB = "지방정부·정부보증 비금융·공공기관"
FIN = "금융기관(정부보증 금융 포함)"
CORP = "소재·에너지·산업재·농업·제조·광업"
CLIENT = Counterparty("가상 공사 A", 0.0, BA_CVA_RW[PUB][0], 0.0003, 0.6, CSA())
DEALER = Counterparty("가상 딜러", 0.2, BA_CVA_RW[FIN][0], 0.00244, 0.6, CSA(vm=True, im=True))
# 사례 CASE["client"]로 고른다 (없으면 "공사A"). 모두 무담보 (netting.py 범위)
CLIENTS = {
    "공사A": CLIENT,                                                                        # 장기 외화 조달 공공기관형: 신용 RW 0%
    "공사B": Counterparty("가상 공사 B", 0.20, BA_CVA_RW[PUB][0], 0.0007, 0.6, CSA()),       # 신용 RW 20% 공공기관형
    "기업C": Counterparty("가상 기업 C", 0.0, BA_CVA_RW[CORP][0], 0.002, 0.6, CSA(), irb=True),  # 대기업, 기본내부등급법
}


def fgn_par_rate(m, ccy, notional, mat) -> float:
    """외화 고정 다리 par 금리: 외화 채권(쿠폰 + 만기 원금)이 액면가가 되는 쿠폰, 외화 할인 커브(USD 담보) 기준.
    c = (1 - DF(T)) / sum(일수 비율 x DF(지급일))."""
    leg = Leg(ccy, notional, "pay", rate=0.0)
    tr = Trade([Leg("KRW", notional * m.spot_quote[ccy], "receive", rate=0.0), leg], float(mat))
    sc = m.schedule(tr, leg)
    df = m.disc_for(leg).df(sc.pay)
    return float((1 - df[-1]) / (sc.accr * df).sum())


def ccs(m, ccy, notional, mat, recv_krw=True, fx_at=None, fgn_rate=0.02):
    """원화 고정 / 외화 고정 통화스왑. 원화 명목 = 외화 명목 x fx_at (없으면 오늘 환율, 시장가).

    fx_at을 주면 그 환율로 원금을 정한 기존 거래(금리는 오늘 시장가 수준)로, 오늘 시가는 원금 환율 차이만큼 생긴다.
    fgn_rate: 외화 쿠폰 (기본 2% 고정, 기존 사례와 같음). "market"이면 외화 par 금리(fgn_par_rate, 실제 외화채 쿠폰에 가까움).
    원화 쿠폰은 어느 쪽이든 par로 푼다.
    """
    d = ("receive", "pay") if recv_krw else ("pay", "receive")
    rate = fgn_par_rate(m, ccy, notional, mat) if fgn_rate == "market" else float(fgn_rate)
    par = par_client(Trade([Leg("KRW", notional * m.spot_quote[ccy], d[0], rate=0.03),
                            Leg(ccy, notional, d[1], rate=rate)], float(mat)), m)
    if fx_at is None:
        return par
    k = next(i for i, l in enumerate(par.legs) if l.ccy == "KRW")
    legs = list(par.legs)
    legs[k] = Leg("KRW", notional * fx_at, legs[k].direction, rate=legs[k].rate)
    return Trade(legs, par.maturity)


def fxfwd(m, ccy, notional, mat, bank_buys_fx=False):
    """FX 선도, 시장가 선도환율(원 소수 둘째 자리 반올림). 기본은 당행 외화 지급 / 원화 수취 (고객이 외화를 산다)."""
    d = ("pay", "receive") if bank_buys_fx else ("receive", "pay")
    t = Trade([Leg("KRW", notional * m.spot_quote[ccy], d[0]), Leg(ccy, notional, d[1])], float(mat), "FXFWD")
    fwd = par_client(t, m).legs[0].notional / notional
    return Trade([Leg("KRW", round(fwd, 2) * notional, d[0]), Leg(ccy, notional, d[1])], float(mat), "FXFWD")


def deal(m, tr, client=CLIENT, dealer=DEALER):
    return build_deal(tr, client, dealer, hedge=market_hedge(tr, m), fee_location="client", fee=0.0)


# 이름 -> (설명, 고객 거래를 만드는 함수 m -> Trade)
TRADES = {
    "USD5": ("USD/KRW 5년 3억달러 (신규, 시장가)", lambda m: ccs(m, "USD", 3e8, 5)),
    "USD10": ("USD/KRW 10년 2억달러 (신규, 시장가)", lambda m: ccs(m, "USD", 2e8, 10)),
    "JPY15": ("JPY/KRW 15년 200억엔 (신규, 시장가)", lambda m: ccs(m, "JPY", 2e10, 15)),
    "JPY30": ("JPY/KRW 30년 100억엔 (신규, 시장가)", lambda m: ccs(m, "JPY", 1e10, 30)),
    "OLD_USD7_LOSS": ("기존 USD/KRW 잔존 7년 2억달러, 원금 환율 1,150원 (원화 약세로 당행 음의 시가)",
                      lambda m: ccs(m, "USD", 2e8, 7, fx_at=1150.0)),
    "OLD_USD7_GAIN": ("기존 USD/KRW 잔존 7년 2억달러, 원금 환율 1,450원 (원화 강세로 당행 양의 시가)",
                      lambda m: ccs(m, "USD", 2e8, 7, fx_at=1450.0)),
    "REV_USD7": ("반대 방향 USD/KRW 7년 1억달러: 당행 원화 지급 / USD 수취 (해외 투자 헤지)",
                 lambda m: ccs(m, "USD", 1e8, 7, recv_krw=False)),
}
