"""VM 상대 MPOR 손실 E/L (M40) 검증.

1. gap_exposure 식 = 정규분포 몬테카를로 (IM 0·양수)
2. mpor_sd = 중첩 시뮬레이션: 경로 상태에서 보유기간만큼 요인을 정확한 분포로 더 움직여 다시 평가한 가치 변화의 표준편차,
   E[max(dV, 0)], E[max(dV - IM, 0)] (보유기간 안에 지급일이 없는 노드)
3. 가격 계산: 마진 기간 0이면 이전과 같다, PD 0이면 없다, 기간 20일 = 10일 x sqrt(2) (IM 0), 무담보는 그대로,
   원화 IRS VM+IM은 IM이 거의 다 덮는다, 통화스왑 VM+IM은 원금 환율 위험이 남는다 (SIMM은 원금 교환 제외),
   Mutual Break 정산 뒤 0, 독립 재계산과 같다
"""
import math
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from linefee.engine import (Scenario, _step_sd, fx_total_variance, gap_exposure, leg_value_paths, mpor_sd,  # noqa: E402
                            simulate, trade_value_paths)
from linefee.market import SNAPSHOT, load, snapshot_guide  # noqa: E402
from linefee.pricing import _el_weights, market_hedge, par_client, run  # noqa: E402
from linefee.regcap import im_profile  # noqa: E402
from linefee.trade import BA_CVA_RW, CSA, BankParams, Counterparty, Leg, MutualBreak, Trade, build_deal  # noqa: E402

FAILS = []
N = [0]


def check(label, ok):
    N[0] += 1
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        FAILS.append(label)


FIN = "금융기관(정부보증 금융 포함)"
CORP = "소재·에너지·산업재·농업·제조·광업"


def ccs(m):
    t = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive", rate=0.03, freq=4),
               Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 5.0)
    return t.bumped(0, round(par_client(t, m).legs[0].rate, 6) - 0.03)


def krw_irs(m):
    mk = lambda r: Trade([Leg("KRW", 1e11, "receive", "fixed", r, 4, "ACT/365", False, "local"),  # noqa: E731
                          Leg("KRW", 1e11, "pay", "float", 0.0, 4, "ACT/365", False, "local")], 5.0, "IRS")
    return mk(round(next(l for l in market_hedge(mk(0.03), m).legs if l.kind == "fixed").rate, 6))


def fxfwd(m):
    t = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive"), Leg("USD", 1e8, "pay")], 1.0, "FXFWD")
    return Trade([Leg("KRW", par_client(t, m).legs[0].notional, "receive"), Leg("USD", 1e8, "pay")], 1.0, "FXFWD")


def test_formula():
    print("1. gap_exposure = 정규분포 몬테카를로")
    z = np.random.default_rng(3).standard_normal(2_000_000)
    for sd, im in ((1.0, 0.0), (1.0, 1.0), (2.0, 0.5), (1.0, 3.0)):
        mc = np.maximum(sd * z - im, 0).mean()
        f = float(gap_exposure(np.array([sd]), im)[0])
        check(f"sd {sd}, IM {im}: 식 {f:.5f} vs MC {mc:.5f}", abs(f - mc) < 3e-3 * max(sd, 1))
    check("IM 0이면 sd / sqrt(2 pi)", abs(float(gap_exposure(np.array([1.0]))[0]) - 1 / math.sqrt(2 * math.pi)) < 1e-12)
    check("sd 0이면 0 (IM 있어도)", float(gap_exposure(np.array([0.0]), 1.0)[0]) == 0.0)


def _inner_values(trade, m, s, j, hold, idx, n_inner, rng):
    """경로 idx의 노드 j 상태에서 hold 뒤 가치 (경로 x 내부 표본). 요인은 시뮬레이션과 같은 분포로 정확히 움직인다."""
    t, th = s.times[j], s.times[j] + hold
    labels = s.labels
    chol = np.linalg.cholesky(s.corr)
    z = rng.standard_normal((len(idx) * n_inner, len(labels))) @ chol.T
    x, var, fx = {}, {}, {"KRW": np.ones((len(idx) * n_inner, 1))}
    for k, lab in enumerate(labels):
        kind, c = lab.split("_")
        if kind == "r":
            kap, sig = s.kappa[c], s.sigma[c]
            x0 = np.repeat(s.x[c][idx, j], n_inner)
            x[c] = (x0 * math.exp(-kap * hold) + _step_sd(sig, kap, hold) * z[:, k])[:, None]
            var[c] = np.array([sig**2 * (th if abs(kap) < 1e-12 else (1 - math.exp(-2 * kap * th)) / (2 * kap))])
        else:
            tv = fx_total_variance(m, c, np.array([t, th]))
            dv = tv[1] - tv[0]
            f0 = np.repeat(s.fx[c][idx, j], n_inner)
            fx[c] = (f0 * m.fwd_fx(c, np.array([th]))[0] / m.fwd_fx(c, np.array([t]))[0]
                     * np.exp(math.sqrt(dv) * z[:, k] - 0.5 * dv))[:, None]
    s2 = Scenario(np.array([th]), x, var, fx, s.kappa, s.corr, labels, s.sigma, s.rate_vol)
    v = sum(leg_value_paths(l, trade, m, s2) for l in trade.legs)[:, 0]
    return v.reshape(len(idx), n_inner)


def test_nested(m):
    print("2. mpor_sd = 중첩 시뮬레이션 (보유기간 안에 지급일이 없는 노드)")
    hold = 10 / 250
    p = BankParams(n_paths=2000, seed=5)
    rng = np.random.default_rng(7)
    for name, tr in (("USD/KRW 5년 CCS", ccs(m)), ("원화 IRS 5년", krw_irs(m)), ("USD/KRW 1년 FX 선도", fxfwd(m))):
        s = simulate(m, tr.currencies, m.end_time(tr), p, local=tr.product == "IRS")
        v = trade_value_paths(tr, m, s)
        sd = mpor_sd(tr, m, s, hold)
        pays = np.concatenate([m.schedule(tr, l).pay for l in tr.legs])
        nodes = [j for j in range(1, len(s.times) - 1)
                 if not ((pays > s.times[j] + 1e-9) & (pays <= s.times[j] + hold + 1e-9)).any()][::5][:4]
        idx = np.arange(0, 2000, 10)   # 200 경로
        im_t = im_profile(tr, s.times, m, p.simm_version)
        for j in nodes:
            dv = _inner_values(tr, m, s, j, hold, idx, 400, rng) - v[idx, j][:, None]
            sd_mc = dv.std(axis=1)
            r_sd = sd[idx, j].mean() / sd_mc.mean()
            e_f = gap_exposure(sd[idx, j]).mean()
            e_mc = np.maximum(dv, 0).mean()
            im = im_t[j] if tr.product != "FXFWD" else 0.0
            e_fi = gap_exposure(sd[idx, j], im).mean()
            e_mci = np.maximum(dv - im, 0).mean()
            ok = abs(r_sd - 1) < 0.03 and abs(e_f / e_mc - 1) < 0.05 and abs(e_fi - e_mci) < 0.05 * e_mc + 1e-6 * abs(e_mc)
            check(f"{name} t={s.times[j]:.2f}: sd 비 {r_sd:.4f}, E[max(dV,0)] 식/MC {e_f / e_mc:.4f}, "
                  f"IM {im / 1e8:.1f}억 초과분 식 {e_fi / 1e8:.3f} vs MC {e_mci / 1e8:.3f}억", ok)


def deal(m, tr, cl_csa, cl_pd=0.002, dl_pd=0.0, dl_csa=None, mb=None, hedge=True):
    cl = Counterparty("고객", 1.0, BA_CVA_RW[CORP][0], cl_pd, 0.6, cl_csa)
    dl = Counterparty("딜러", 0.5, BA_CVA_RW[FIN][0], dl_pd, 0.6, dl_csa or CSA(vm=True, im=True))
    return build_deal(tr, cl, dl, hedge=market_hedge(tr, m) if hedge else None, fee=10.0, mutual_break=mb)


def test_pricing(m):
    print("3. 가격 계산")
    p = BankParams(n_paths=4000, seed=11)
    p0 = replace(p, vm_mpor_days=0)
    tr = ccs(m)
    d = deal(m, tr, CSA(vm=True))
    r, r0 = run(d, m, p), run(d, m, p0)
    el = r.costs.get("E/L (고객)", 0.0)
    check(f"VM만 고객: E/L {el / 1e8:.4f}억 > 0", el > 0)
    check("마진 기간 0이면 E/L 없음, 다른 비용은 같다",
          "E/L (고객)" not in r0.costs and all(abs(r.costs[k] - v) < 1e-6 for k, v in r0.costs.items()))
    r20 = run(d, m, replace(p, vm_mpor_days=20))
    ratio = r20.costs["E/L (고객)"] / el
    check(f"20일 / 10일 = sqrt(2) ({ratio:.4f})", abs(ratio / math.sqrt(2) - 1) < 0.02)
    check("PD 0이면 E/L 없음", "E/L (고객)" not in run(deal(m, tr, CSA(vm=True), cl_pd=0.0), m, p).costs)
    ru = run(deal(m, tr, CSA()), m, p)
    ru_base = run(deal(m, tr, CSA()), m, p0)
    check("무담보 고객 E/L은 그대로", abs(ru.costs["E/L (고객)"] - ru_base.costs["E/L (고객)"]) < 1e-6)
    # 독립 재계산: 같은 시뮬레이션으로 sd·익스포저·PD 가중
    ct = d.client_trade   # build_deal이 VM 고객 거래 할인을 담보 통화 커브로 바꾼다 (M24)
    s = simulate(m, ct.currencies | d.hedge_trade.currencies, max(m.end_time(ct), m.end_time(d.hedge_trade)), p)
    end = m.end_time(ct)
    sdv = mpor_sd(ct, m, s, 10 / 250) * ((end - s.times) > 1e-9)[None, :]
    w = _el_weights(s.times, m.disc["KRW"].df(s.times), 0.002, 0.6)
    indep = (gap_exposure(sdv) @ w).mean()
    check(f"독립 재계산과 같다 ({indep / 1e8:.6f} vs {el / 1e8:.6f}억)", abs(indep - el) < 1e-6 * el)
    # IM: 원화 IRS는 IM이 거의 다 덮는다, 통화스왑은 원금 환율 위험(SIMM 제외)이 남는다
    irs = krw_irs(m)
    e_vm = run(deal(m, irs, CSA(vm=True)), m, p).costs["E/L (고객)"]
    e_im = run(deal(m, irs, CSA(vm=True, im=True)), m, p).costs.get("E/L (고객)", 0.0)
    check(f"원화 IRS: VM+IM E/L / VM만 = {e_im / e_vm:.4f} (< 2%)", e_im / e_vm < 0.02)
    c_im = run(deal(m, tr, CSA(vm=True, im=True)), m, p).costs["E/L (고객)"]
    check(f"통화스왑: VM+IM도 원금 환율 위험이 남는다 ({c_im / el:.2f} x VM만, 0.2~0.9)", 0.2 < c_im / el < 0.9)
    # 딜러 쪽 (PD 있는 딜러)
    rd = run(deal(m, tr, CSA(), dl_pd=0.0005), m, p)
    check(f"PD 있는 VM+IM 딜러도 E/L ({rd.costs.get('E/L (딜러)', 0) / 1e8:.4f}억)", rd.costs.get("E/L (딜러)", 0) > 0)
    # Mutual Break: 정산 뒤 0 → E/L이 줄어든다
    rb = run(deal(m, tr, CSA(vm=True), mb=MutualBreak(2.0, "both")), m, p)
    check(f"Mutual Break 2년: E/L {rb.costs['E/L (고객)'] / 1e8:.4f} < {el / 1e8:.4f}억",
          0 < rb.costs["E/L (고객)"] < 0.6 * el)
    # FX 선도 VM 고객
    rf = run(deal(m, fxfwd(m), CSA(vm=True)), m, p)
    check(f"FX 선도 VM 고객 E/L {rf.costs.get('E/L (고객)', 0) / 1e8:.4f}억 > 0", rf.costs.get("E/L (고객)", 0) > 0)
    check("파라미터 검사: 마진 기간 음수 거부", any("마진 기간" in e for e in replace(p, vm_mpor_days=-1).problems()))


if __name__ == "__main__":
    if not SNAPSHOT.exists():
        sys.exit(snapshot_guide(SNAPSHOT))
    mk = load()
    test_formula()
    test_nested(mk)
    test_pricing(mk)
    print(f"단정 {N[0]}개, 실패: " + (", ".join(FAILS) if FAILS else "없음"))
    sys.exit(1 if FAILS else 0)
