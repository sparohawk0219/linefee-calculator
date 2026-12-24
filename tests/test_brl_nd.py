"""BRL(M41)·ND 차액결제(M42) 단정. 스냅샷 필요 (BRL 자료가 있는 스냅샷).

python -m tests.test_brl_nd
스냅샷 날짜에 묶인 절대값은 단정하지 않는다 (호가 재현, 동치, 시장가 0, martingale, 미분으로 단정).
"""
import json
import sys
from dataclasses import replace

import numpy as np
import QuantLib as ql

from linefee import curves as cv
from linefee.engine import factor_setup, nd_scale, simulate, trade_forward_value, trade_value_paths, trade_value_today
from linefee.market import SNAPSHOT, load, snapshot_guide
from linefee.pricing import market_gap, market_hedge, par_client, run
from linefee.regcap import ir_risk_weights, simm_im
from linefee.trade import (CSA, BankParams, Counterparty, Leg, Trade, build_deal, fixed_amounts, rate_derivative)
from simm import PARAMS
from tests._check import Checker

c = Checker()
CORP = Counterparty("기업 고객", 1.0, 0.03, pd=0.005)
DEALER = Counterparty("딜러", 0.5, 0.05, csa=CSA(vm=True, im=True))


def brl_ccs(m, mat=5.0):
    """은행: BRL 고정(BUS/252, 반기) 수취, USD SOFR 지급. ND (USD 차액결제)."""
    usd = 1e7
    return Trade([Leg("BRL", usd * usdbrl(m), "receive",
                      rate=0.115, freq=2, day_count="BUS/252"),
                  Leg("USD", usd, "pay", kind="float", freq=4, day_count="ACT/360")], mat, nd=True)


def brl_ndf(m, mat=1.0):
    """은행: USD 수취, BRL 지급 (USDBRL NDF)."""
    return Trade([Leg("USD", 1e7, "receive"), Leg("BRL", 1e7 * usdbrl(m) * 1.07, "pay")], mat, "FXFWD", nd=True)


def usdkrw_ccs(m, nd):
    return Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive", rate=0.03, freq=4),
                  Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 5.0, nd=nd)


def usdbrl(m):
    return m.spot_quote["USD"] / m.spot_quote["BRL"]


def rules():
    print("R 거래 검사·BUS/252 지수 복리")
    for f, why in ((lambda: Trade([Leg("BRL", 1e8, "receive"), Leg("USD", 2e7, "pay")], 1.0, "FXFWD"), "BRL 인도 거래 거부"),
                   (lambda: Trade([Leg("KRW", 1e10, "receive", rate=0.03), Leg("KRW", 1e10, "pay", kind="float")],
                                  5.0, "IRS", nd=True), "ND IRS 거부")):
        try:
            f()
            c.ok(why, False)
        except ValueError:
            c.ok(why, True)
    acc = np.array([0.49, 0.51, 0.50])
    for kind in ("fixed", "zero"):
        leg = Leg("BRL", 1e8, "receive", kind=kind, rate=0.12, day_count="BUS/252")
        amt = fixed_amounts(leg, acc)
        want = 1e8 * ((1.12) ** acc - 1) if kind == "fixed" else np.r_[0, 0, 1e8 * (1.12 ** acc.sum() - 1)]
        c.ok(f"BUS/252 {kind}: 지급액 = 명목 x ((1+r)^(영업일/252) - 1)", np.allclose(amt, want, rtol=1e-12))
        h = 1e-6
        fd = (fixed_amounts(replace(leg, rate=0.12 + h), acc) - fixed_amounts(replace(leg, rate=0.12 - h), acc)) / (2 * h)
        c.ok(f"BUS/252 {kind}: 금리 미분 = 중심차분", np.allclose(rate_derivative(leg, acc), fd, rtol=1e-6))
    leg = Leg("KRW", 1e8, "receive", kind="zero", rate=0.03)
    c.ok("단리 제로: 금리 미분 기존 식 그대로", np.isclose(rate_derivative(leg, acc)[-1],
                                                     1e8 * np.prod(1 + 0.03 * acc) * np.sum(acc / (1 + 0.03 * acc))))


def market(m):
    print("M BRL 커브·변동성·요인")
    snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    s, today = snap["spot"]["USDBRL"], cv.qdate(m.as_of)
    sd = cv.spot_date(today, ["USD", "BRL"])
    t0 = cv.DC365.yearFraction(today, sd)
    cal = cv.calendar(["USD", "BRL"])
    err = 0.0
    for k, pts in snap["fx_pts_BRL"].items():
        t = cv.DC365.yearFraction(today, cal.adjust(sd + ql.Period(k), ql.ModifiedFollowing))
        f = s * (m.disc["USD"].df(t) / m.disc["USD"].df(t0)) / (m.disc["BRL"].df(t) / m.disc["BRL"].df(t0))
        err = max(err, abs(f - s - pts) * 1e4)
    c.ok("USDBRL NDF 포인트 1주~10년 재현 (0.01pip 이내)", err < 0.01, f"{err:.5f}pip")
    c.ok("BRLKRW 호가 = USDKRW / USDBRL", np.isclose(m.spot_quote["BRL"], snap["spot"]["USD"] / s))
    rho = snap["hist"]["fx_cross_corr"]["BRL"]
    for n, v in m.fx_vol["BRL"].items():
        su, sb = m.fx_vol["USD"][n], m.cross_vol["BRL"][n]
        c.ok(f"BRLKRW {n}년 변동성 = sqrt(UK^2 + UB^2 - 2 rho UK UB)", np.isclose(v**2, su**2 + sb**2 - 2 * rho * su * sb))
    labels, sigma, corr = factor_setup(m, {"USD", "BRL"}, 5.0, BankParams())
    c.ok("요인: r_USD r_KRW r_BRL fx_USD fx_BRL", labels == ["r_USD", "r_KRW", "r_BRL", "fx_USD", "fx_BRL"], str(labels))
    c.ok("상관행렬 양정치", np.linalg.eigvalsh(corr).min() > 0)
    labels3, _, _ = factor_setup(m, {"USD", "KRW", "JPY"}, 5.0, BankParams())
    c.ok("기존 통화만이면 기존 요인 그대로", labels3 == ["r_USD", "r_KRW", "r_JPY", "fx_USD", "fx_JPY"])


def nd(m):
    print("N ND 차액결제: 고정일 배수, 인도 거래와의 차이")
    d, n = usdkrw_ccs(m, False), usdkrw_ccs(m, True)
    sc = nd_scale(n.legs[0], n, m)
    c.ok("USD 다리 배수 = 1", np.all(nd_scale(n.legs[1], n, m) == 1.0))
    c.ok("인도 거래 배수 = 1", np.all(nd_scale(d.legs[0], d, m) == 1.0))
    c.ok("KRW 다리 배수: 1 ± 0.1% (고정일~결제일 2영업일 할인 차이)", np.all(np.abs(sc - 1) < 1e-3), f"{sc.min():.6f}~{sc.max():.6f}")
    fix = cv.fixing_times(m.as_of, n.product, n.calendar_ccys, 60, 4, "KRW")
    pay = m.schedule(n, n.legs[0]).pay
    c.ok("고정일은 결제일보다 앞 (2영업일, 주말 포함 2~6일)", np.all((pay - fix > 1.5 / 365) & (pay - fix < 6.5 / 365)))
    diff = trade_value_today(n, m) - trade_value_today(d, m)
    # 원금 x 금리차(USD - KRW) x 고정일~결제일(2영업일, 주말 포함 최대 6일) 수준
    c.ok("ND - 인도 가치 차이 < 명목의 0.05%", abs(diff) < 5e-4 * 1e8 * m.spot_quote["USD"], f"{diff:,.0f}원")


def pricing(m):
    print("P BRL/USD ND 통화스왑·NDF 시장가·조정 단위")
    for name, tr in (("BRL/USD ND CCS 5년", brl_ccs(m)), ("USDBRL NDF 1년", brl_ndf(m))):
        h = market_hedge(tr, m, DEALER)
        c.ok(f"{name}: 시장가 헤지 가치 0 (|v| < 1원)", abs(trade_value_today(h, m)) < 1.0, f"{trade_value_today(h, m):.4f}")
        p0 = par_client(tr, m)
        c.ok(f"{name}: 시장가 고객 거래 market_gap = 0", abs(market_gap(p0, m)) < 1e-9)
        delta = 0.0010 if tr.product == "CCS" else 0.02
        g = market_gap(p0.favoured("receive", delta), m)
        tol = 2e-3 if tr.product == "CCS" else 1e-9   # CCS: BUS/252 지수 복리는 금리에 비선형이라 1차 근사
        c.ok(f"{name}: favoured(delta) -> market_gap = delta", abs(g / delta - 1) < tol, f"{g:.6f} / {delta}")
    tr = brl_ccs(m)
    c.ok("BRL/USD 거래의 일정 통화 = BRL·USD", tr.calendar_ccys == ("BRL", "USD"))
    p = BankParams(n_paths=20000)
    s = simulate(m, set(tr.calendar_ccys), m.end_time(tr), p)
    v = trade_value_paths(tr, m, s)[:, 1:]
    fwd = trade_forward_value(tr, m, s.times)[1:]
    z = np.abs(v.mean(axis=0) - fwd) / (v.std(axis=0, ddof=1) / np.sqrt(v.shape[0]))
    c.ok("BRL/USD CCS martingale: 표준오차 3배 초과 시점 5% 이하", (z > 3).mean() <= 0.05, f"{int((z > 3).sum())}/{len(z)}")


def capital(m):
    print("C SIMM·전체 계산")
    c.ok("SIMM 2.8: BRL 금리는 고변동성 표", list(ir_risk_weights("BRL", PARAMS["2.8+2512"], "2.8+2512"))
         == PARAMS["2.8+2512"]["rw_high"])
    c.ok("SIMM 2.8: KRW·USD는 일반, JPY는 저변동성 그대로",
         list(ir_risk_weights("KRW", PARAMS["2.8+2512"], "")) == PARAMS["2.8+2512"]["rw_regular"]
         and list(ir_risk_weights("JPY", PARAMS["2.8+2512"], "")) == PARAMS["2.8+2512"]["rw_low"])
    tr = brl_ccs(m)
    try:
        simm_im(tr, 0.0, m, "2.9+2606")
        c.ok("SIMM 2.9: BRL 금리 거래는 원문 미확인 오류", False)
    except ValueError:
        c.ok("SIMM 2.9: BRL 금리 거래는 원문 미확인 오류", True)
    p = BankParams(n_paths=2000)
    for name, t in (("BRL/USD ND CCS 5년", brl_ccs(m)), ("USDBRL NDF 1년", brl_ndf(m))):
        r = run(build_deal(par_client(t, m), CORP, DEALER, fee=10.0 if t.product == "CCS" else 0.05), m, p)
        c.ok(f"{name}: 전체 계산 결과가 유한", np.isfinite(r.net) and np.isfinite(r.total_cost), f"순마진 {r.net / 1e8:+.3f}억")
    vm_only = Counterparty("딜러 VM", 0.5, 0.05, csa=CSA(vm=True))   # IM 차이(I절)를 빼고 고정일 효과만 본다
    nd5 = run(build_deal(par_client(usdkrw_ccs(m, True), m), CORP, vm_only, fee=10.0), m, p)
    dl5 = run(build_deal(par_client(usdkrw_ccs(m, False), m), CORP, vm_only, fee=10.0), m, p)
    c.ok("USD/KRW 5년 (VM만 딜러): ND와 인도 순마진 차이 < 1%", abs(nd5.net - dl5.net) < 0.01 * abs(dl5.net),
         f"ND {nd5.net / 1e8:+.4f}억, 인도 {dl5.net / 1e8:+.4f}억")

def initial_margin(m):
    print("I ND 거래 IM (M42: 차액결제는 IM 대상, 면제는 실물 인수도만)")
    v = "2.8+2512"
    rw_fx = PARAMS[v]["rw_fx"] * 0.01
    dl, ndc = usdkrw_ccs(m, False), usdkrw_ccs(m, True)
    im_dl, im_nd = simm_im(dl, 0.0, m, v), simm_im(ndc, 0.0, m, v)
    krw = dl.legs[0].notional
    nofx = replace(ndc, legs=[replace(l, final_exchange=False) for l in ndc.legs])
    im_nofx = simm_im(nofx, 0.0, m, v)
    c.ok("USD/KRW CCS: 인도 IM = 만기 원금 교환 없는 ND IM (인도는 원금 제외)", abs(im_dl - im_nofx) < 1e-6 * im_dl,
         f"{im_dl / 1e8:.2f}억 / {im_nofx / 1e8:.2f}억")
    c.ok("USD/KRW CCS: ND는 원금 포함 (IM >= FX 위험가중치 x 원금 x 0.9)", im_nd >= 0.9 * rw_fx * krw, f"{im_nd / 1e8:.2f}억")
    fwd = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive"), Leg("USD", 1e8, "pay")], 1.0, "FXFWD")
    c.ok("인도 FX 선도 IM 0", simm_im(fwd, 0.0, m, v) == 0.0)
    ndf = brl_ndf(m)
    im_ndf = simm_im(ndf, 0.0, m, v)
    brl = ndf.legs[1].notional * float(m.fwd_fx("BRL", 0.0))
    c.ok("USDBRL NDF: IM >= FX 위험가중치 x BRL 원화 명목 x 0.9", im_ndf >= 0.9 * rw_fx * brl, f"{im_ndf / 1e8:.2f}억")
    p = BankParams(n_paths=2000)
    dealer = Counterparty("딜러", 0.5, 0.05, pd=0.005, csa=CSA(vm=True, im=True))
    el = {}
    for name, t in (("인도", dl), ("ND", ndc)):
        r = run(build_deal(par_client(t, m), CORP, dealer, fee=10.0), m, p)
        el[name] = r.costs["E/L (딜러)"]
    c.ok("VM+IM 딜러 MPOR E/L: ND(원금 IM) < 인도의 1/5", el["ND"] < el["인도"] / 5,
         f"ND {el['ND'] / 1e8:.4f}억, 인도 {el['인도'] / 1e8:.4f}억")



if __name__ == "__main__":
    if not SNAPSHOT.exists():
        print(snapshot_guide(SNAPSHOT))
        sys.exit(0)
    mk = load()
    if "BRL" not in mk.disc:
        print("스냅샷에 BRL 자료(M41)가 없어 건너뜀")
        sys.exit(0)
    rules()
    market(mk)
    nd(mk)
    pricing(mk)
    capital(mk)
    initial_margin(mk)
    c.finish()
