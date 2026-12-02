"""콜러블 스왑·예금 (M31~M33) 단정. 스냅샷과 스왑션 변동성 파일 필요. python -m tests.test_callable"""
import sys
from dataclasses import replace
from math import sqrt
from statistics import NormalDist

import numpy as np

from linefee import callable as cl
from linefee.market import SNAPSHOT, SWPT_SNAPSHOT, load, snapshot_guide, swaption_vol
from linefee.pricing import breakeven, fee_unit_pv, market_hedge, run
from linefee.trade import (BA_CVA_RW, CSA, BankParams, CallSpec, Counterparty, Leg, Trade, build_deal,
                           fixed_amounts, zero_accrual)
from tests._check import Checker

c = Checker()
leg = Leg("USD", 100.0, "receive", "zero", 0.05, 1, "ACT/360", False)
acc = np.array([1.0, 1.0, 1.0])
c.ok("제로 다리: 마지막에만 명목 x (복리 - 1)", np.allclose(fixed_amounts(leg, acc), [0, 0, 100 * (1.05**3 - 1)]))
c.ok("제로 누적 계수", abs(zero_accrual(leg, acc, 1) - 1.05**2) < 1e-12)
c.ok("CallSpec 미러는 권리자를 바꾼다", CallSpec(1, 1, "bank").flipped().holder == "counterparty")
dep = Trade([Leg("USD", 100.0, "pay", "fixed", 0.04, 1, "ACT/360", True)], 5.0, "IRS", call=CallSpec(), form="deposit")
c.ok("예금 라인피 방향: 은행이 주는 금리를 낮춘다", dep.favoured("receive", 1e-4).legs[0].rate < 0.04)

if not SNAPSHOT.exists() or not SWPT_SNAPSHOT.exists():
    sys.exit(snapshot_guide(SNAPSHOT) if not SNAPSHOT.exists() else "스왑션 변동성 파일이 없습니다 (fetch_swaptions).")
m = load()
p = BankParams(n_paths=2000)
N = 100e6


def swap(rate, mat, first, kind="fixed"):
    return Trade([Leg("USD", N, "receive", kind, rate, 1, "ACT/360", False, "local"),
                  Leg("USD", N, "pay", "float", 0.0, 1, "ACT/360", False, "local")], mat, "IRS",
                 call=CallSpec(first, 1, "bank"))


# 콜일이 하나면 유럽형 스왑션: Bachelier(시장 정규 변동성)와 같아야 한다
nd = NormalDist()
for first, mat, k in ((9.0, 10.0, 0.0455), (1.0, 2.0, 0.035), (4.0, 5.0, 0.055)):
    ct = swap(k, mat, first)
    vc, vh, sol = cl.values_today(ct, ct.mirrored(), m, p)
    tk = sol.calls[0]
    fl0, an0 = cl._payer_parts(ct.mirrored(), m, tk, np.zeros(1), 0.0, sol.lgm.kappa)
    f, a = fl0[0] / an0[0], an0[0] * m.disc_for(ct.legs[0]).df(tk)
    vol = swaption_vol(m, "USD", tk, m.end_time(ct) - tk)
    d = (f - k) / (vol * sqrt(tk))
    bach = a * ((f - k) * nd.cdf(d) + vol * sqrt(tk) * nd.pdf(d))
    opt = float(np.interp(0, sol.xs, sol.option["client"][0])) / N
    c.ok(f"유럽형 {tk:.0f}y{mat - first:.0f}y K {k:.2%}: 모형 {opt * 1e4:.1f}bp vs Bachelier {bach * 1e4:.1f}bp (1bp 이내)",
         abs(opt - bach) < 1e-4)
    c.ok("미러 두 거래의 가치 합 0", abs(vc + vh) < 1e-6 * N * m.spot["USD"])

ct = swap(0.04, 10.0, 1.0)
corp = Counterparty("기업", 1.0, BA_CVA_RW["기타"][0], 0.002, 0.6, CSA())
dealer = Counterparty("딜러", 0.2, BA_CVA_RW["금융기관(정부보증 금융 포함)"][0], 0.0005, 0.6, CSA(vm=True, im=True),
                      interbank=True)
h = market_hedge(ct, m, dealer, p)
c.ok("딜러 라인 콜러블 Par 헤지의 거래일 가치 0", abs(cl.values_today(ct, h, m, p)[1]) < 1e-6 * N * m.spot["USD"])
deal = build_deal(ct, corp, dealer, fee=10.0)
r = run(deal, m, p)
unit = fee_unit_pv(deal, m)
c.ok("BTB 첫날 이익 = 라인피 x 콜 반영 연금", abs(r.day1 - (r.v0_client + r.v0_hedge)) < 1 and
     abs((r.day1 - cl.values_today(replace(deal.client_trade, legs=ct.legs), deal.hedge_trade, m, p)[0]
          - cl.values_today(replace(deal.client_trade, legs=ct.legs), deal.hedge_trade, m, p)[1]) / unit * 1e4 - 10.0) < 0.05)
c.ok("콜 반영 연금은 콜 없는 연금보다 작다", unit < fee_unit_pv(replace(deal, client_trade=replace(deal.client_trade, call=None),
                                                         hedge_trade=replace(deal.hedge_trade, call=None)), m))
c.ok("콜된 경로는 노출이 줄어든다 (콜 전 비율 단조 감소)", np.all(np.diff(r.alive) <= 1e-12) and r.alive[-1] < 1)

dep = Trade([Leg("USD", N, "pay", "zero", 0.05, 1, "ACT/360", True, "local")], 30.0, "IRS", call=CallSpec(1.0, 1, "bank"),
            form="deposit")
rd = run(build_deal(dep, corp, dealer, hedge=cl.deposit_hedge(dep), fee=10.0), m, p)
c.ok("예금: 고객 신용·CVA 자본과 E/L 없음", not any(k.startswith(("KVA (고객", "E/L (고객")) for k in rd.costs))
c.ok("예금: 받은 원금은 조달 이익 (FVA < 0)", rd.costs["FVA (조달)"] < 0)
be = breakeven(build_deal(dep, corp, dealer, hedge=cl.deposit_hedge(dep), fee=10.0), m, p, base=rd)
c.ok("예금 손익분기가 수렴", be.converged)

# SIMM vega·곡률 (v2.8+2512 원문: VRW 0.20, HVR 0.74, SF = 0.5 min(1, 14/D))
from linefee.regcap import curvature_sf, simm_curvature_margin, simm_vega_margin
c.ok("곡률 척도 함수: 2주 50%, 1년 1.9%", abs(curvature_sf(np.array([14 / 365]))[0] - 0.5) < 1e-12
     and abs(curvature_sf(np.array([1.0]))[0] - 0.5 * 14 / 365) < 1e-12)
one = np.zeros(12); one[4] = 100.0
c.ok("vega 마진 한 vertex = 0.20 x 노출", abs(simm_vega_margin(one, "2.8+2512") - 20.0) < 1e-9)
z = 2.5758293035489004
c.ok("곡률 마진 한 vertex 양수: (1 + lambda) x CVR / HVR^2", abs(simm_curvature_margin(one, "2.8+2512") - 100 * z**2 / 0.74**2) < 1e-6)
c.ok("곡률 마진 한 vertex 음수: 0", simm_curvature_margin(-one, "2.8+2512") == 0.0)
c.ok("2.9 원문 미확인이면 vega 미반영", simm_vega_margin(one, "2.9+2606") is None)
hz = swap(0.04, 10.0, 1.0, "zero").mirrored()
tz = np.linspace(0, m.end_time(hz), 41)
calls, vr = cl.vega_profile(hz, m, p, tz)
sol0 = cl.solve(hz.mirrored(), hz, m, p, tz)
_orig = cl.swaption_vol
cl.swaption_vol = lambda *a, **k: _orig(*a, **k) * 1.01
sol1 = cl.solve(hz.mirrored(), hz, m, p, tz)
cl.swaption_vol = _orig
par_v = (np.interp(0, sol1.xs, sol1.option["hedge"][0]) - np.interp(0, sol0.xs, sol0.option["hedge"][0])) / 0.01
c.ok(f"콜일별 vega 합 {vr[0].sum() / 1e6:.2f}mn ~ 전체 변동성 1% vega {par_v / 1e6:.2f}mn (10% 이내)",
     abs(vr[0].sum() / par_v - 1) < 0.10)
c.finish()
