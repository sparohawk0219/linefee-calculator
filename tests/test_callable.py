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

# 거꾸로 풀기 수치 (L-093): 30년 제로 예금 콜 반영 파가 격자에 수렴하고 시간 격자에 불변
dep30 = Trade([Leg("USD", N, "pay", "zero", 0.05, 1, "ACT/360", True, "local")], 30.0, "IRS", call=CallSpec(1.0, 1, "bank"),
              form="deposit")


def hedge_par(pp):
    hd = cl.par_hedge(dep30, m, pp)
    return next(l for l in hd.legs if l.kind == "zero").rate


par30 = hedge_par(p)
_saved = (cl.X_PER_SD, cl.CONV_SD, cl.X_MAX_POINTS)
cl.X_PER_SD, cl.CONV_SD, cl.X_MAX_POINTS = 4 * cl.X_PER_SD, 2 * cl.CONV_SD, 4 * cl.X_MAX_POINTS
try:
    par30_fine = hedge_par(p)
finally:
    cl.X_PER_SD, cl.CONV_SD, cl.X_MAX_POINTS = _saved
c.ok(f"30년 제로 예금 콜 반영 파: x 간격 1/4·커널 폭 2배에서 {1e4 * (par30_fine - par30):+.2f}bp (1bp 이내)",
     abs(par30_fine - par30) < 1e-4)
p_half = replace(p, dt=p.dt / 2, min_steps=2 * p.min_steps)
h30 = cl.deposit_hedge(replace(dep30, legs=[replace(dep30.legs[0], rate=par30)]))
v_a, v_b = cl.values_today(dep30, h30, m, p), cl.values_today(dep30, h30, m, p_half)
c.ok("시간 격자 절반에서 거래일 가치(고객·헤지) 0.01bp 이내 불변",
     max(abs(v_a[0] - v_b[0]), abs(v_a[1] - v_b[1])) < 1e-6 * N * m.spot["USD"] and len(v_b[2].grid) > len(v_a[2].grid))
c.ok("시간 격자 절반에서 콜 반영 파 0.01bp 이내 불변", abs(hedge_par(p_half) - par30) < 1e-6)

# 자기 일관성: 딜러 최적 행사의 헤지 옵션 가치(은행 기준) <= 고정 전략(콜 안 함 = 0, 콜일 하나에서 확정 콜 = 유럽형)
sol30 = v_a[2]
n_c = len(sol30.calls)
fixed_o = []
for k in range(n_c):
    ex_k = [np.full(len(sol30.xs), j == k) for j in range(n_c)]
    ok_, _, _ = cl._induct(h30, m, sol30.lgm, sol30.xs, sol30.grid, sol30.calls, sol30.call_idx, decide=False, exercise=ex_k)
    fixed_o.append(float(np.interp(0.0, sol30.xs, ok_[0])))
o_berm = cl._at0(sol30, "hedge")
tol = 1e-7 * N
c.ok(f"버뮤단 O {o_berm / N * 1e4:,.0f}bp <= 콜 안 함 0, 첫 콜일 확정 콜 {fixed_o[0] / N * 1e4:,.0f}bp, "
     f"콜일별 유럽형 최소 {min(fixed_o) / N * 1e4:,.0f}bp", o_berm <= min(fixed_o + [0.0]) + tol)
# 첫 콜일 확정 콜 O를 거꾸로 풀기(시뮬레이션 시점 포함 격자)와 t1에서 직접 가우스 적분(사다리꼴 +-10sd)으로 비교
t1, kap = float(sol30.calls[0]), sol30.lgm.kappa
z1 = float(sol30.lgm.zeta(t1)[0])
yq = np.linspace(-10, 10, 4001)
wq = np.exp(-0.5 * yq * yq)
wq[[0, -1]] *= 0.5
wq /= wq.sum()
xq = sqrt(z1) * yq
h1 = float(cl._h(t1, kap))
numer1 = np.exp(h1 * xq + 0.5 * h1 * h1 * z1) / m.disc_for(cl.call_leg(h30)).df(t1)
o_direct = float(wq @ ((cl.exercise_value(h30, m, int(sol30.call_idx[0]))
                         - cl.underlying(h30, m, t1, xq, z1, kap, after=True)) / numer1))
c.ok(f"첫 콜일 확정 콜 O: 거꾸로 풀기 {fixed_o[0] / N * 1e4:,.1f}bp vs 직접 적분 {o_direct / N * 1e4:,.1f}bp (5bp 이내)",
     abs(fixed_o[0] - o_direct) < 5e-4 * N)

# 콜 금지 기간 (L-094): 기념일이 월말 주말로 당겨지거나 첫 분기가 90일이어도 첫 콜일이 빠지지 않는다 (평가일과 무관한 구조)


def krw_q(mat, first):
    return Trade([Leg("KRW", 1e11, "receive", "fixed", 0.03, 4, "ACT/365", False, "local"),
                  Leg("KRW", 1e11, "pay", "float", 0.0, 4, "ACT/365", False, "local")], mat, "IRS",
                 call=CallSpec(first, 4, "bank"))


for asof in (m.as_of, "2026-01-28", "2026-05-27", "2026-07-29"):
    m_d = replace(m, as_of=asof)
    _, i10 = cl.call_times(swap(0.04, 10.0, 1.0), m_d)
    n5, n1 = len(cl.call_times(krw_q(5.0, 0.25), m_d)[0]), len(cl.call_times(krw_q(1.0, 0.25), m_d)[0])
    c.ok(f"평가일 {asof}: USD 10NC1 첫 콜 순번 {i10[0]}·콜 {len(i10)}회, KRW 분기 NC3M 5년 {n5}회·1년 {n1}회 (0, 9, 19, 3)",
         i10[0] == 0 and len(i10) == 9 and n5 == 19 and n1 == 3)
_, i_stub = cl.call_times(swap(0.04, 2.5, 1.0), m)
c.ok(f"앞 stub(2.5년 NC1 연 1회): 6개월 지급일은 콜일이 아니다 (첫 콜 순번 {i_stub[0]})", list(i_stub) == [1])

# vega 캐시 (L-101): 같은 source·as_of라도 스왑션 변동성이 바뀌면 다시 푼다. 같은 입력이면 다시 풀지 않는다
h3 = swap(0.04, 3.0, 1.0).mirrored()
t3 = np.linspace(0, m.end_time(h3), 13)
r_a = cl.vega_profile(h3, m, p, t3)
m_v = replace(m, swpt={**m.swpt, "USD": {**m.swpt["USD"], "vol": np.asarray(m.swpt["USD"]["vol"], float) * 1.2}})
r_b = cl.vega_profile(h3, m_v, p, t3)
c.ok(f"스왑션 변동성 x1.2 (같은 source·as_of): 거래일 vega {r_a[1][0].sum() / 1e6:.4f} -> {r_b[1][0].sum() / 1e6:.4f}mn (달라짐)",
     m_v.source == m.source and m_v.as_of == m.as_of and not np.allclose(r_a[1], r_b[1]))
c.ok("같은 입력 두 번째 vega_profile은 다시 풀지 않는다 (같은 배열 객체)", cl.vega_profile(h3, m_v, p, t3)[1] is r_b[1])

# 관리자 kappa p (L-111): 조정 단위 가치와 시장가 차이를 run과 같은 파라미터로 푼다 (짧은 거래)
from linefee.pricing import _solve_leg, market_gap  # noqa: E402

p3 = BankParams(n_paths=2000, rate_mean_reversion=0.03)
ct3 = swap(0.04, 3.0, 1.0)
h3p = market_hedge(ct3, m, dealer, p3)           # 화면 set_irs_par: 저장 파라미터로 맞춘 파 쿠폰
par3 = h3p.mirrored()
deal3 = build_deal(par3, corp, dealer, fee=10.0)
side3, _ = _solve_leg(deal3)
u_p = cl.unit_value(deal3.client_trade, side3, m, p3, hedge=deal3.hedge_trade)
c.ok("fee_unit_pv(deal, m, p) = cl.unit_value(..., p, ...) (kappa 3%)", abs(fee_unit_pv(deal3, m, p3) / u_p - 1) < 1e-9)
c.ok("fee_unit_pv의 p 기본값은 BankParams()와 같다 (기존 호출 호환)",
     abs(fee_unit_pv(deal3, m) / fee_unit_pv(deal3, m, BankParams()) - 1) < 1e-12)
gap3 = market_gap(par3, m, p3) * 1e4
c.ok(f"그 p의 파 쿠폰 고객 거래: market_gap(..., p) {gap3:+.4f}bp = 0 (0.01bp 이내)", abs(gap3) < 0.01)

# FVA 표준오차 (L-112): 콜러블 E[B]는 경로 평균이므로 FVA 경로 변동이 net_se에 들어간다 (KRW 5NC1 예금 BTB)
dealer_krw = Counterparty("딜러(KRW 담보)", 0.2, BA_CVA_RW["금융기관(정부보증 금융 포함)"][0], 0.0, 0.6, CSA(vm=True, ccy="KRW"))
dep5 = Trade([Leg("KRW", 1e11, "pay", "fixed", 0.04, 4, "ACT/365", True, "local")], 5.0, "IRS", call=CallSpec(1.0, 1, "bank"),
             form="deposit")
dep5 = replace(dep5, legs=[replace(dep5.legs[0], rate=round(next(l for l in market_hedge(dep5, m).legs
                                                                   if l.kind in ("fixed", "zero")).rate, 6))])
deal5 = build_deal(dep5, corp, dealer_krw, hedge=cl.deposit_hedge(dep5), fee=5.0)
r_f = run(deal5, m, p)
r_0 = run(deal5, m, replace(p, ftp_spread=0.0, ftp_spread_krw=0.0))
c.ok(f"콜러블 예금: net_se {r_f.net_se / 1e8:.4f}억 >= 5 x (FTP 스프레드 0 run의 {r_0.net_se / 1e8:.5f}억)", r_f.net_se >= 5 * r_0.net_se)
c.finish()
