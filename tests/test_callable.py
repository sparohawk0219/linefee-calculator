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

# SIMM 민감도는 옵션 포함 가치 V(r+1bp) - V(r) (M35, L-096·L-097·L-095). 짧은 거래로
from simm import VERTICES, vertex_pv01  # noqa: E402
from linefee.curves import Curve  # noqa: E402
from linefee.regcap import _flows_for_simm, im_profile, simm_im  # noqa: E402
from linefee.trade import collateralised  # noqa: E402


def base_vertex(tr, mk, t):
    """기초 현금흐름 vertex delta (엔진 _flows_for_simm + vertex_pv01, 통화 단위)."""
    out = np.zeros(len(VERTICES))
    for lg in tr.legs:
        tau, amt = _flows_for_simm(lg, tr, t, mk)
        if len(tau):
            out += lg.sign * vertex_pv01(mk.disc_for(lg), t, tau, amt)
    return out


def parallel(mk, ccy, h=1e-4):
    """그 통화 할인·추정·자국 담보 커브 모두 zero +1bp (스왑션 정규 변동성은 그대로)."""
    def b(d):
        return {**d, ccy: Curve(d[ccy].times, d[ccy].logdf - h * d[ccy].times, d[ccy].name)}
    return replace(mk, disc=b(mk.disc), proj=b(mk.proj), local=b(mk.local), _curve_cache={})


ct6 = swap(0.04, 6.0, 1.0)
h6 = ct6.mirrored()
t6 = np.linspace(0, m.end_time(h6), 25)
cl._SENS_CACHE = {}
s6 = cl.simm_sens(h6, m, p, t6)
sv = (base_vertex(h6, m, 0.0).sum() + s6.delta[0].sum()) * m.spot["USD"]
full6 = cl.values_today(ct6, h6, parallel(m, "USD"), p)[1] - cl.values_today(ct6, h6, m, p)[1]
c.ok(f"t=0 옵션 포함 delta vertex 합 {sv / 1e6:.3f}백만원 ~ 전체 재평가(평행 +1bp, sigma 다시 맞춤) {full6 / 1e6:.3f}백만원 (3% 이내)",
     abs(sv / full6 - 1) < 0.03)
c.ok(f"옵션이 기초 delta를 상쇄한다 (콜러블 {sv / 1e6:.3f} vs 기초 {base_vertex(h6, m, 0.0).sum() * m.spot['USD'] / 1e6:.3f}백만원)",
     abs(sv) < abs(base_vertex(h6, m, 0.0).sum() * m.spot["USD"]))
after6 = t6 >= s6.calls[-1] - 1e-9
c.ok("마지막 콜일 뒤 노드: 옵션 delta 0, FX용 가치 = 기초 선도가치, vega 0",
     after6.sum() >= 2 and np.all(s6.delta[after6] == 0) and np.all(s6.value[after6] == cl.forward_value(h6, m, t6[after6]))
     and np.all(s6.vega[after6] == 0))
c.ok("마지막 콜일 뒤 노드: IM = 기초 스왑 IM (민감도 인자 없는 식과 같은 값)",
     np.array_equal(im_profile(h6, t6, m, p.simm_version, s6)[after6], im_profile(h6, t6, m, p.simm_version)[after6]))
c.ok(f"t=0 읽는 상태 x* = 0, 격자 끝에 붙은 노드 {s6.clipped}개", s6.xstar[0] == 0.0 and s6.clipped == 0)
sol6 = cl.solve(h6.mirrored(), h6, m, p, t6)
i6 = int(np.argmin(abs(t6 - 2.5)))
g6 = {round(float(t), 10): k for k, t in enumerate(sol6.grid)}[round(float(t6[i6]), 10)]
z6 = float(sol6.lgm.zeta(t6[i6])[0])
u_x = float(cl.underlying(h6, m, t6[i6], np.array([s6.xstar[i6]]), z6, sol6.lgm.kappa, after=True)[0])
uf6 = cl.forward_value(h6, m, t6[i6:i6 + 1])[0]
c.ok(f"t={t6[i6]:.2f}: 기초 가치(x* {s6.xstar[i6]:+.5f}) = 엔진 선도가치 (원금 대비 1e-6 이내)", abs(u_x - uf6) < 1e-6 * N)
sig6 = list(sol6.lgm.sigma[:1]) + [cl._fit_sigma(h6, m, sol6.lgm.kappa, sol6.calls, list(sol6.lgm.sigma[:1]), 1, 1 + cl.VEGA_BUMP)]
for j in range(2, len(sol6.calls)):
    sig6.append(cl._fit_sigma(h6, m, sol6.lgm.kappa, sol6.calls, sig6, j))
zb6 = float(cl.Lgm(sol6.lgm.kappa, sol6.lgm.knots, np.array(sig6)).zeta(t6[i6])[0])
xb6 = cl._shifted_state(h6, m, t6[i6], zb6, sol6.lgm.kappa, s6.xstar[i6], float(sol6.xs[1] - sol6.xs[0]), u_x)
ub6 = float(cl.underlying(h6, m, t6[i6], np.array([xb6]), zb6, sol6.lgm.kappa, after=True)[0])
c.ok(f"변동성 bump 모형에서 다시 찾은 상태 x^_b {xb6:+.6f} (x* {s6.xstar[i6]:+.6f}, zeta {z6:.3e} -> {zb6:.3e})의 기초 가치 = 기준 상태 "
     f"기초 가치 (상대 1e-8)", abs(ub6 / u_x - 1) < 1e-8 and abs(zb6 - z6) > 1e-12)
c.ok("같은 입력 두 번째 simm_sens는 다시 풀지 않는다 (같은 객체)", cl.simm_sens(h6, m, p, t6) is s6)
m_c = replace(m, proj={**m.proj, "USD": Curve(m.proj["USD"].times, m.proj["USD"].logdf * 1.01, m.proj["USD"].name)},
              _curve_cache={})
s6c = cl.simm_sens(h6, m_c, p, t6)
c.ok("커브 노드만 바꾼 시장 (같은 source·as_of): 다시 풀어 delta가 달라진다",
     m_c.source == m.source and m_c.as_of == m.as_of and s6c is not s6 and not np.allclose(s6c.delta, s6.delta))

# KRW 콜러블 (딜러 USD 담보 VM+IM): FX용 가치는 엔진과 같은 기준 (변동 다리를 명목 교환으로 바꾸지 않는다)
dealer_usd = Counterparty("헤지 딜러", 0.2, BA_CVA_RW["금융기관(정부보증 금융 포함)"][0], 0.0, 0.6, CSA(vm=True, im=True))
kz = Trade([Leg("KRW", 1e11, "receive", "zero", 0.03, 1, "ACT/365", False, "local"),
            Leg("KRW", 1e11, "pay", "float", 0.0, 4, "ACT/365", False, "local")], 4.0, "IRS", call=CallSpec(2.0, 1, "bank"))
hk = collateralised(kz.mirrored(), dealer_usd)
tk4 = np.linspace(0, m.end_time(hk), 17)
sk = cl.simm_sens(hk, m, p, tk4, vega=False)
vk = cl.values_today(collateralised(kz, dealer_usd), hk, m, p)[1]
c.ok(f"KRW 콜러블: t=0 FX용 가치 {sk.value[0] / 1e8:.4f}억 = values_today 헤지 가치 {vk / 1e8:.4f}억 (1원 이내)",
     abs(sk.value[0] - vk) < max(1.0, 1e-6 * abs(vk)) and sk.vega is None)
cl_ = collateralised(kz, dealer_usd)
skc = cl.simm_sens(hk, m, p, tk4, client=cl_, vega=False)
vkc = cl.values_today(cl_, hk, m, p)[0]
c.ok(f"고객 쪽 (콜러블 스왑, 행사는 딜러 판단): t=0 FX용 가치 {skc.value[0] / 1e8:.4f}억 = values_today 고객 가치 {vkc / 1e8:.4f}억",
     abs(skc.value[0] - vkc) < max(1.0, 1e-6 * abs(vkc)))

# 비콜러블: im_profile(민감도 인자 없음)은 이 배치 전과 같은 식 (기초 현금흐름 delta, FX 기준은 _flows_for_simm PV)
irs = collateralised(Trade([Leg("KRW", 1e11, "receive", "fixed", 0.03, 4, "ACT/365", False, "local"),
                            Leg("KRW", 1e11, "pay", "float", 0.0, 4, "ACT/365", False, "local")], 3.0, "IRS"), dealer_usd)
ti = np.linspace(0, m.end_time(irs), 13)
im_i = im_profile(irs, ti, m, p.simm_version)
ref_i = [simm_im(irs, float(t), m, p.simm_version) if t < m.end_time(irs) - 1e-9 else 0.0 for t in ti]
pv1 = sum(lg.sign * float(np.sum(a * m.disc_for(lg).df(1.0 + tt) / m.disc_for(lg).df(1.0)))
          for lg in irs.legs for tt, a in [_flows_for_simm(lg, irs, 1.0, m)])
c.ok("비콜러블 im_profile = 노드별 simm_im, simm_im(옵션 delta 0, FX 기준 = _flows_for_simm PV)과 같다",
     np.array_equal(im_i, np.array(ref_i))
     and abs(simm_im(irs, 1.0, m, p.simm_version, opt_delta=np.zeros(len(VERTICES)), fx_value=pv1)
             - simm_im(irs, 1.0, m, p.simm_version)) < 1e-6)

# 경로별 IM (M36): 상태 사다리, 경로 상태 x^로 보간, 콜된 경로 0, 받은 IM은 경로별 NICA, 낸 IM은 경로별 MVA. 짧은 거래로
from linefee import pricing  # noqa: E402
from linefee.engine import simulate  # noqa: E402
from linefee.regcap import im_ladder, path_im, path_mean, sa_ccr_ead  # noqa: E402

n_l, c_l = len(s6.z), len(s6.z) // 2
c.ok(f"사다리 {n_l}점 ±{cl.IM_LADDER_SD:g}sd: 가운데 z = 0, 점 = x* + z sqrt(zeta), t = 0은 모든 점이 0",
     s6.z[c_l] == 0.0 and np.array_equal(s6.ladder[:, c_l], s6.xstar) and np.all(s6.ladder[0] == 0.0)
     and np.allclose(s6.ladder[i6], s6.xstar[i6] + s6.z * sqrt(z6), rtol=0, atol=1e-12))
_saved_l = (cl.IM_LADDER_N, cl.IM_LADDER_SD)
cl.IM_LADDER_N = 1
try:
    s6_1 = cl.simm_sens(h6, m, p, t6)
finally:
    cl.IM_LADDER_N, cl.IM_LADDER_SD = _saved_l
c.ok("사다리 가운데 점 민감도 = 사다리 1점(N = 1, x* 한 상태) 계산 (delta·value·vega·상태 array_equal)",
     s6_1 is not s6 and s6_1.ladder.shape[1] == 1
     and all(np.array_equal(a[:, c_l], b[:, 0]) for a, b in ((s6.ladder_delta, s6_1.ladder_delta),
                                                            (s6.ladder_value, s6_1.ladder_value),
                                                            (s6.ladder_vega, s6_1.ladder_vega), (s6.ladder, s6_1.ladder)))
     and np.array_equal(s6.delta, s6_1.delta) and np.array_equal(s6.vega, s6_1.vega))
s6_a = cl.simm_sens(h6, m, p, t6)       # 되돌린 상수 (캐시 4개라 s6은 밀려났을 수 있다)
c.ok("캐시: 사다리 상수를 바꾸면 다시 계산하고(위 N = 1은 다른 객체), 같은 입력이면 같은 객체, 되돌린 값은 처음과 같다",
     s6_1 is not s6 and cl.simm_sens(h6, m, p, t6) is s6_a and s6_a.ladder.shape[1] == n_l
     and np.array_equal(s6_a.ladder_delta, s6.ladder_delta) and np.array_equal(s6_a.ladder_vega, s6.ladder_vega))
lad6 = s6.ladder[i6]
tgt6 = cl.underlying(h6, m, t6[i6], lad6, z6, sol6.lgm.kappa, after=True)   # 변동성 bump: 목표 = U_fwd + gap_k = u(t, x_k)
xb6l = cl._shifted_state(h6, m, t6[i6], zb6, sol6.lgm.kappa, lad6, float(sol6.xs[1] - sol6.xs[0]), tgt6)
ub6l = cl.underlying(h6, m, t6[i6], xb6l, zb6, sol6.lgm.kappa, after=True)
c.ok(f"모든 사다리 점: 변동성 bump 모형에서 다시 찾은 상태의 기초 가치 = 목표 (상대 최대 {np.max(np.abs(ub6l / tgt6 - 1)):.1e}, 1e-8 이내)",
     np.all(np.abs(ub6l / tgt6 - 1) < 1e-8) and not np.array_equal(xb6l, lad6))
x_one = np.array([cl._shifted_state(h6, m, t6[i6], zb6, sol6.lgm.kappa, float(x), float(sol6.xs[1] - sol6.xs[0]), float(u))
                  for x, u in zip(lad6, tgt6)])
c.ok("상태 재탐색: 점 배열로 푼 값 = 점마다 따로 푼 값", np.array_equal(x_one, xb6l))

# 경로 상태 x^ (deal_paths)와 사다리 (simm_sens)는 같은 LGM 좌표다
deal6 = build_deal(ct6, corp, dealer, fee=10.0)
cd6, hd6 = deal6.client_trade, deal6.hedge_trade
sc6 = simulate(m, cd6.currencies | hd6.currencies, max(m.end_time(cd6), m.end_time(hd6)), p, local=True)
uf_sc = cl.forward_value(hd6, m, sc6.times)
_tvp = cl.trade_value_paths


def _fake_paths(tr, mk, sc):
    """헤지 0번 경로를 기초 가치 = U_fwd(t)인 합성 경로로 바꾼다."""
    v = _tvp(tr, mk, sc)
    if tr is hd6:
        v = v.copy()
        v[0] = uf_sc * sc.fx["USD"][0]
    return v


cl.trade_value_paths = _fake_paths
try:
    pr6 = cl.deal_paths(cd6, hd6, m, sc6, p)
finally:
    cl.trade_value_paths = _tvp
ss6 = cl.simm_sens(hd6, m, p, sc6.times)
last6 = float(ss6.calls[-1])
mid6 = (sc6.times > 0) & (sc6.times < last6 - 1e-9)
sd_sc = np.sqrt(ss6.lgm.zeta(sc6.times))
c.ok("deal_paths와 simm_sens의 LGM이 같다 (sigma·kappa·x 격자 array_equal)",
     np.array_equal(pr6.sol.lgm.sigma, ss6.lgm.sigma) and pr6.sol.lgm.kappa == ss6.lgm.kappa
     and np.array_equal(pr6.sol.lgm.knots, ss6.lgm.knots) and np.array_equal(pr6.sol.xs, ss6.xs))
dx6 = np.abs(pr6.xhat[0, mid6] - ss6.xstar[mid6]) / sd_sc[mid6]
c.ok(f"기초 가치 = U_fwd(t)인 합성 경로의 x^ = x*(t) (사다리 노드 {mid6.sum()}개, 최대 {dx6.max():.1e}sd, 1e-6sd 이내)",
     mid6.sum() >= 3 and dx6.max() <= 1e-6)

v6 = p.simm_version
im6 = path_im(hd6, sc6.times, m, v6, ss6, pr6.xhat, pr6.alive)
lim6 = im_ladder(hd6, sc6.times, m, v6, ss6)
base6 = im_profile(hd6, sc6.times, m, v6)
after_sc = (sc6.times >= last6 - 1e-9) & (sc6.times < m.end_time(hd6) - 1e-9)
c.ok(f"경로 IM: 콜된 경로·시점({int((pr6.alive == 0).sum())}칸)은 0", (pr6.alive == 0).any() and np.all(im6[pr6.alive == 0] == 0.0))
c.ok(f"경로 IM: 마지막 콜일 뒤 노드({after_sc.sum()}개) = alive x im_profile(민감도 인자 없음)",
     after_sc.sum() >= 2 and all(np.array_equal(im6[:, i], pr6.alive[:, i] * base6[i]) for i in np.flatnonzero(after_sc)))
c.ok("경로 IM: t = 0 열은 모든 경로가 같고 x* 한 상태 IM (im_profile(sens))과 같다, 만기 뒤 0",
     np.all(im6[:, 0] == im6[0, 0]) and im6[0, 0] == im_profile(hd6, sc6.times, m, v6, ss6)[0]
     and np.all(im6[:, sc6.times >= m.end_time(hd6) - 1e-9] == 0.0))
c.ok("사다리 가운데 점 IM = im_profile(sens) (x* 한 상태, 사다리 노드)",
     np.array_equal(lim6[mid6, c_l], im_profile(hd6, sc6.times, m, v6, ss6)[mid6]))
# 합성 상태: 사다리 점 위는 그 점 IM, 점 사이는 이웃 두 값 사이
i_m = int(np.flatnonzero(mid6)[len(np.flatnonzero(mid6)) // 2])
xl = ss6.ladder[i_m]
xh_syn = np.full_like(pr6.xhat, np.nan)
mids = (xl[:-1] + xl[1:]) / 2
xh_syn[:, i_m] = np.resize(np.concatenate([xl, mids]), xh_syn.shape[0])
im_syn = path_im(hd6, sc6.times, m, v6, ss6, xh_syn, np.ones_like(pr6.alive))[:, i_m]
k_pts = len(xl)
lo6, hi6 = np.minimum(lim6[i_m, :-1], lim6[i_m, 1:]), np.maximum(lim6[i_m, :-1], lim6[i_m, 1:])
c.ok(f"t={sc6.times[i_m]:.2f}: 사다리 점에 놓인 x^의 IM = 그 점 IM, 점 사이는 이웃 두 값 사이",
     np.array_equal(im_syn[:k_pts], lim6[i_m]) and np.all((im_syn[k_pts:2 * k_pts - 1] >= lo6) & (im_syn[k_pts:2 * k_pts - 1] <= hi6)))
xh_out = np.where(np.isnan(xh_syn), np.nan, 0.0)
xh_out[0, i_m], xh_out[1, i_m] = xl[0] - 10 * sd_sc[i_m], xl[-1] + 10 * sd_sc[i_m]
im_out = path_im(hd6, sc6.times, m, v6, ss6, xh_out, np.ones_like(pr6.alive))[:2, i_m]
c.ok("사다리 밖 x^는 끝값", im_out[0] == lim6[i_m, 0] and im_out[1] == lim6[i_m, -1])

# sa_ccr_ead: (경로 x 시점) 받은 IM
tr_e = Trade([Leg("KRW", 1.4e11, "receive", rate=0.03, freq=4),
              Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 5.0)
te = np.array([0.0, 1.0, 2.0])
fx_e = {"KRW": np.ones((3, 3)), "USD": np.full((3, 3), 1400.0)}
v_e = np.array([[3e9, 3e9, 3e9], [-3e9, -1e9, 2e9], [5e8, -4e9, 1e9]])
im1 = np.array([5e9, 2e9, 1e9])
cases = ((CSA(vm=True, im=True), 0.0), (CSA(vm=True, im=True, vm_collateral="bond"), 0.0),
         (CSA(vm=True, im=True, vm_collateral="bond"), 0.04))
c.ok("sa_ccr_ead: 모든 행이 같은 2차원 IM = 1차원 IM (현금 VM+IM, 채권 h = 0, h = 0.04 비트 동일)",
     all(np.array_equal(sa_ccr_ead(v_e, tr_e, te, fx_e, cs, np.tile(im1, (3, 1)), 2.0, vm_haircut=h_),
                        sa_ccr_ead(v_e, tr_e, te, fx_e, cs, im1, 2.0, vm_haircut=h_)) for cs, h_ in cases))
im2 = np.array([[5e9, 2e9, 1e9], [0.0, 1e8, 0.0], [1e10, 3e8, 2e9]])
cs_b = cases[2][0]
e2 = sa_ccr_ead(v_e, tr_e, te, fx_e, cs_b, im2, 2.0, vm_haircut=0.04)
from linefee.regcap import addon_before_mf  # noqa: E402
add_e = addon_before_mf(tr_e, te, fx_e, 2.0, None) * np.where(2.0 - te > 1e-9, 1.5 * sqrt(cs_b.reg_mpor_days / 250), 0.0)[None, :]
nica2 = im2 * (1 - cs_b.im_haircut)
x_e = 0.04 * np.maximum(v_e, 0.0) - nica2
mult_e = np.minimum(1.0, 0.05 + 0.95 * np.exp(np.minimum(x_e / np.maximum(1.9 * add_e, 1e-9), 0.0)))
want_e = 1.4 * (np.maximum(x_e, 0.0) + mult_e * add_e)
c.ok("sa_ccr_ead 채권 VM+IM (h = 0.04), 행마다 다른 IM: RC = max(h max(V, 0) - NICA_p, 0), 승수도 행별 (손계산)",
     np.allclose(e2, want_e, rtol=1e-12, atol=0) and len({tuple(r_) for r_ in e2}) == 3)

# 작은 pricing.run (콜러블 VM+IM 딜러, 경로 200개): Run.im = 경로 평균 IM, MVA = 경로별 합의 평균, 받은 IM = 낸 IM = EAD의 IM
_pim, _ead = pricing.path_im, pricing.sa_ccr_ead
seen = {}


def _cap_pim(*a):
    seen.setdefault("im", []).append(_pim(*a))
    return seen["im"][-1]


def _cap_ead(v, tr, times, fx, csa, im_r, *a, **k):
    seen.setdefault("ead_im", []).append(im_r)
    return _ead(v, tr, times, fx, csa, im_r, *a, **k)


pricing.path_im, pricing.sa_ccr_ead = _cap_pim, _cap_ead
try:
    p_s = BankParams(n_paths=200, im_funding_spread=0.0012)
    r_s = run(deal6, m, p_s)
finally:
    pricing.path_im, pricing.sa_ccr_ead = _pim, _ead
im_s = seen["im"][0]
disc_s, trap_s = m.disc["KRW"].df(r_s.times), pricing._trap(r_s.times)
mva_s = np.mean([(im_s[k] * 0.0012 * disc_s) @ trap_s for k in range(im_s.shape[0])])
c.ok(f"작은 run: 딜러 IM은 (경로 x 시점) {im_s.shape}, EAD가 받은 IM과 같은 행렬",
     len(seen["im"]) == 1 and im_s.shape == (200, len(r_s.times)) and any(e is im_s for e in seen["ead_im"]))
c.ok("작은 run: Run.im = 경로 평균 IM (모든 경로가 같은 t = 0은 그 값)",
     np.array_equal(r_s.im, path_mean(im_s)) and np.allclose(r_s.im, im_s.mean(axis=0), rtol=1e-12, atol=0)
     and r_s.im[0] == im_s[0, 0])
c.ok(f"작은 run: s_IM 12bp MVA {r_s.costs['MVA (딜러 IM)'] / 1e6:.4f}백만원 = 경로별 sum IM s D trap의 평균",
     abs(r_s.costs["MVA (딜러 IM)"] / mva_s - 1) < 1e-12)

# 비콜러블 VM+IM: MVA·Run.im·EAD의 IM은 이 배치 전 식 (시점별 한 값)
irs3 = Trade([Leg("USD", N, "receive", "fixed", 0.04, 1, "ACT/360", False, "local"),
              Leg("USD", N, "pay", "float", 0.0, 1, "ACT/360", False, "local")], 3.0, "IRS")
seen.clear()
pricing.sa_ccr_ead = _cap_ead
try:
    d_n = build_deal(irs3, corp, dealer, fee=10.0)
    r_n = run(d_n, m, p_s)
finally:
    pricing.sa_ccr_ead = _ead
im_n = im_profile(d_n.hedge_trade, r_n.times, m, v6)
c.ok("비콜러블: Run.im = im_profile, MVA = im_profile s D trap (옛 식), EAD에 1차원 IM",
     np.array_equal(r_n.im, im_n)
     and r_n.costs["MVA (딜러 IM)"] == float(im_n * 0.0012 * m.disc["KRW"].df(r_n.times) @ pricing._trap(r_n.times))
     and any(e.ndim == 1 and np.array_equal(e, im_n) for e in seen["ead_im"]))
c.finish()
