"""케이스 풀 공통: 가상 고객·딜러, 거래 만드는 함수, 거래 목록.

가상 공사 A: 해외에서 여러 통화로 장기 조달하는 공공기관 (신용 RW 0%, BA-CVA 공공 투자등급, PD 0.03%, LGD 60%, CSA 없음).
거래 방향: 공사가 외화채를 발행해 받은 외화를 원화로 바꾸는 스왑 = 당행 원화 수취 / 외화 지급 (반대 방향 거래는 따로 표시).
헤지: 가상 딜러 (VM+IM). 딜러 쪽 비용·FVA·운영위험은 상계 효과가 없어 건별과 같다 (netting.py).
새 거래가 필요한 사례는 그 사례 파일의 EXTRA에 (설명, 만드는 함수)로 넣는다.
"""
from datetime import date
from pathlib import Path

from linefee.market import _set_today, load
from linefee.pricing import market_hedge, par_client
from linefee.trade import BA_CVA_RW, CSA, Counterparty, Leg, Trade, build_deal

HIST = Path(__file__).resolve().parents[2] / "local" / "lab" / "portfolio" / "hist"   # hist_market가 만든 체결일 시장

PUB = "지방정부·정부보증 비금융·공공기관"
FIN = "금융기관(정부보증 금융 포함)"
CORP = "소재·에너지·산업재·농업·제조·광업"
CLIENT = Counterparty("가상 공사 A", 0.0, BA_CVA_RW[PUB][0], 0.0003, 0.6, CSA())
DEALER = Counterparty("가상 딜러", 0.2, BA_CVA_RW[FIN][0], 0.00244, 0.6, CSA(vm=True, im=True))
# 사례 CASE["client"]로 고른다 (없으면 "공사A"). 무담보 또는 VM만 (netting.py 범위)
BOND_VM_H = 0.02   # 보험사 채권 VM 담보차감률 (가정: 국고채 중장기물 수준)
CLIENTS = {
    "공사A": CLIENT,                                                                        # 장기 외화 조달 공공기관형: 신용 RW 0%
    "공사B": Counterparty("가상 공사 B", 0.20, BA_CVA_RW[PUB][0], 0.0007, 0.6, CSA()),       # 신용 RW 20% 공공기관형
    "기업C": Counterparty("가상 기업 C", 0.0, BA_CVA_RW[CORP][0], 0.002, 0.6, CSA(), irb=True),  # 대기업, 기본내부등급법
    # 보험사: 금융기관 섹터, 기본내부등급법(감독 LGD 45%), AA급 PD 0.05%. 채권 VM (일일, 임계치 0, 담보차감률 2%)
    "보험D": Counterparty("가상 보험사 D", 0.0, BA_CVA_RW[FIN][0], 0.0005, 0.6,
                         CSA(vm=True, vm_collateral="bond", vm_haircut=BOND_VM_H), irb=True, irb_lgd=0.45),
    "보험D_h6": Counterparty("가상 보험사 D (채권 VM, 담보차감 6%)", 0.0, BA_CVA_RW[FIN][0], 0.0005, 0.6,
                            CSA(vm=True, vm_collateral="bond", vm_haircut=0.06), irb=True, irb_lgd=0.45),   # 비교용: h 6%
    "보험D현금": Counterparty("가상 보험사 D (현금 VM)", 0.0, BA_CVA_RW[FIN][0], 0.0005, 0.6,
                            CSA(vm=True), irb=True, irb_lgd=0.45),            # 비교용: 담보차감 0
    "보험D무담보": Counterparty("가상 보험사 D (무담보)", 0.0, BA_CVA_RW[FIN][0], 0.0005, 0.6, CSA(),
                              irb=True, irb_lgd=0.45),                         # 비교용: CSA 없음
    # 일반 기업: 무담보, 만기 최대 5년, 기본내부등급법
    "기업E": Counterparty("가상 기업 E (BBB급)", 0.0, BA_CVA_RW[CORP][0], 0.004, 0.6, CSA(), irb=True, sales_eok=3000),
    "기업F": Counterparty("가상 기업 F (BB급 중소)", 0.0, BA_CVA_RW[CORP][1], 0.015, 0.6, CSA(), irb=True, sales_eok=500),
    "기업G": Counterparty("가상 기업 G (A급)", 0.0, BA_CVA_RW[CORP][0], 0.001, 0.6, CSA(), irb=True, sales_eok=20000),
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
    rate = fgn_par_rate(m, ccy, notional, mat) if fgn_rate == "market" else float(fgn_rate)
    # par_client는 당행 수취 다리를 푼다. 원화 쿠폰을 풀려고 당행 원화 수취로 만든 뒤, 당행 외화 수취면 방향만 뒤집는다
    par = par_client(Trade([Leg("KRW", notional * m.spot_quote[ccy], "receive", rate=0.03),
                            Leg(ccy, notional, "pay", rate=rate)], float(mat)), m)
    if not recv_krw:
        par = par.mirrored()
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


_SEASONED = {}


def _at_trade_date(day: str, build):
    """체결일 시장(HIST/snap_<day>.json)에서 build(m_t)로 거래를 만들고 QuantLib 평가일을 되돌린다."""
    f = HIST / f"snap_{day}.json"
    if not f.exists():
        raise FileNotFoundError(f"{f} 없음: python -m lab.portfolio.hist_market 먼저 (체결일 {', '.join(hist_dates())})")
    from linefee.market import SNAPSHOT
    import json
    cur = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["as_of"]
    try:
        return build(load(f))
    finally:
        _set_today(cur)


def hist_dates() -> list:
    return sorted(p.stem[5:] for p in HIST.glob("snap_*.json"))


def _remaining(m, day: str, mat: float) -> float:
    """오늘(m.as_of) 기준 잔존만기 (년, 월 단위 반올림)."""
    el = (date.fromisoformat(m.as_of) - date.fromisoformat(day)).days / 365.25
    rem = round((mat - el) * 12) / 12
    if rem <= 0:
        raise ValueError(f"{day} 체결 {mat}년 거래는 {m.as_of}에 이미 만기")
    return rem


def seasoned(m, ccy, notional, day, mat, recv_krw=True, fgn_rate="market"):
    """과거 체결일 day에 시장가(par)로 체결한 통화스왑의 오늘 잔존 거래.

    체결일 시장으로 ccs(fgn_rate="market"이면 외화 쿠폰 = 그날 외화 par 금리, 원화 쿠폰 par, 원화 명목 = 외화 명목 x 그날 환율)를
    만들고, 쿠폰·명목은 그대로 둔 채 만기만 오늘 기준 잔존만기로 바꾼다 (지급일은 오늘 기준으로 다시 잡는 근사).
    """
    key = ("ccs", ccy, notional, day, mat, recv_krw, fgn_rate)
    if key not in _SEASONED:
        _SEASONED[key] = _at_trade_date(day, lambda mt: ccs(mt, ccy, notional, mat, recv_krw, fgn_rate=fgn_rate))
    return Trade(list(_SEASONED[key].legs), _remaining(m, day, mat))


def seasoned_fwd(m, ccy, notional, day, mat, bank_buys_fx=False):
    """과거 체결일 day의 시장가 FX 선도(그날 선도환율)의 오늘 잔존 거래."""
    key = ("fwd", ccy, notional, day, mat, bank_buys_fx)
    if key not in _SEASONED:
        _SEASONED[key] = _at_trade_date(day, lambda mt: fxfwd(mt, ccy, notional, mat, bank_buys_fx))
    t = _SEASONED[key]
    return Trade(list(t.legs), _remaining(m, day, mat), "FXFWD")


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
