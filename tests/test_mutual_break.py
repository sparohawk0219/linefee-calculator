"""Mutual Break (M38) 단정: N년 1회, 무조건 실행, 자본은 break 불인정(정산 전 원래 만기). 스냅샷 필요.

python -m tests.test_mutual_break
스냅샷 날짜에 묶인 절대값은 단정하지 않는다 (같은 난수의 독립 계산·조항 간 동치로 단정).
"""
import sys
from dataclasses import replace

import numpy as np

from linefee.engine import simulate, trade_value_paths
from linefee.market import SNAPSHOT, load, snapshot_guide
from linefee.pricing import _el_weights, _trap, break_mask, break_time, breakeven, market_hedge, run
from linefee.trade import CSA, BankParams, CallSpec, Counterparty, Leg, MutualBreak, Trade, build_deal
from tests._check import Checker

c = Checker()
CORP = Counterparty("기업 고객", 1.0, 0.03, pd=0.005)
DEALER = Counterparty("딜러", 0.5, 0.05, csa=CSA(vm=True, im=True))
BANK = Counterparty("은행 고객", 0.5, 0.05, pd=0.001, csa=CSA(vm=True, im=True), interbank=True)


def rel(a, b):
    return abs(a - b) / max(abs(b), 1e-300)


def ccs(m, mat=10.0):
    return Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive", rate=0.03, freq=4),
                  Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], mat)


def deal(m, mb=None, fee_location="client", client=CORP):
    return build_deal(ccs(m), client, DEALER, fee_location=fee_location, fee=10.0, mutual_break=mb)


def mask_checks():
    print("M1 break_mask: 같은 간격 격자에서 사다리꼴 x 비율 = int_0^{t_b} (상수), t_b에 연속")
    t = np.linspace(0.0, 10.0, 41)
    for tb in (5.0, 5.0027, 5.13, 5.2, 0.3):
        got = float(_trap(t) @ break_mask(t, tb))
        c.ok(f"t_b = {tb}", abs(got - tb) < 1e-12, f"{got:.12f}")
    a, b = break_mask(t, 5.1 - 1e-9), break_mask(t, 5.1 + 1e-9)
    c.ok("t_b가 칸 경계를 지나도 비율이 연속", np.abs(a - b).max() < 1e-6)
    for kw, why in ((dict(at=5.0, side="x"), "거래 종류 오류"), (dict(at=0.0), "0년")):
        try:
            MutualBreak(**kw)
            c.ok(f"MutualBreak 값 검사: {why} 거부", False)
        except ValueError:
            c.ok(f"MutualBreak 값 검사: {why} 거부", True)
    c.ok("BankParams.problems: 해지·재헤지 비용 >= 0", BankParams(break_cost_bp=-1.0).problems() != []
         and BankParams(break_cost_bp=2.0).problems() == [])


def engine_checks(m):
    p = BankParams(n_paths=2000)
    base = run(deal(m), m, p)
    d_both = deal(m, MutualBreak(5.0, "both"))
    tb = break_time(d_both, m)
    both = run(d_both, m, p)
    a = break_mask(both.times, tb)

    print("M2 둘 다 정산 (N = 5년)")
    c.ok("정산 시점 = 5년 지급일 (5년 ~ 5년 + 허용)", 5.0 - 0.05 <= tb < 5.05, f"t_b = {tb:.4f}")
    c.ok("Run.mutual_break 기록", both.mutual_break == {"at": 5.0, "side": "both", "time": tb})
    c.ok("첫날 이익은 그대로 (정산가에 남은 수수료 가치 포함)", both.day1 == base.day1)
    full = a == 1.0
    same = all(np.array_equal(both.capital[k][full], base.capital[k][full]) for k in base.capital)
    c.ok("정산 전 필요자본 = break 없는 거래 (자본은 break 불인정: 원래 만기)", same)
    c.ok("정산 뒤 필요자본 0", all(np.all(both.capital[k][a == 0.0] == 0.0) for k in both.capital))
    for k in ("E/L (고객)", "FVA (조달)", "KVA (고객 신용)", "KVA (고객 CVA)"):
        c.ok(f"{k}: break 없는 거래보다 작다", both.costs[k] < base.costs[k],
             f"{both.costs[k]:,.0f} / {base.costs[k]:,.0f}")
    c.ok("고객 기대 노출: 정산 뒤 0", np.all(both.ee_client[a == 0.0] == 0.0))

    print("M3 E/L 독립 계산: 평균 max(V_고객, 0) x 비율 @ E/L 가중치 (같은 시드)")
    tr = d_both.client_trade
    s = simulate(m, tr.currencies | d_both.hedge_trade.currencies,
                 max(m.end_time(tr), m.end_time(d_both.hedge_trade)), p)
    v = trade_value_paths(tr, m, s)
    want = float((np.maximum(v, 0) * a[None, :] @ _el_weights(s.times, m.disc["KRW"].df(s.times), CORP.pd, CORP.lgd)).mean())
    c.ok("E/L (고객)", rel(both.costs["E/L (고객)"], want) < 1e-9, f"{both.costs['E/L (고객)']:,.2f} / {want:,.2f}")

    print("M4 고객 쪽만: 헤지 해지 (비용 0이면 둘 다와 같고, 비용은 연 bp x 원화 명목 x int D dt)")
    cl0 = run(deal(m, MutualBreak(5.0, "client")), m, p)
    c.ok("비용 0: 둘 다와 비용 항목이 같다", cl0.costs == both.costs)
    pc = replace(p, break_cost_bp=2.0)
    cl2 = run(deal(m, MutualBreak(5.0, "client")), m, pc)
    t = np.linspace(tb, m.end_time(d_both.hedge_trade), 201)
    want = 2e-4 * 1e8 * float(m.spot["USD"]) * float(m.disc["KRW"].df(t) @ _trap(t))
    want = max(want, 2e-4 * 1e8 * m.spot_quote["USD"] * float(m.disc["KRW"].df(t) @ _trap(t)))
    c.ok("Mutual Break (헤지 해지) 손계산", rel(cl2.costs["Mutual Break (헤지 해지)"], want) < 1e-9,
         f"{cl2.costs['Mutual Break (헤지 해지)']:,.0f} / {want:,.0f}")
    c.ok("둘 다 정산에는 해지 비용 없음", not any(k.startswith("Mutual") for k in run(d_both, m, pc).costs))

    print("M5 헤지 쪽만: 같은 조건 재헤지로 근사 (수수료가 고객 다리면 비용 0일 때 break 없는 거래와 같다)")
    h0 = run(deal(m, MutualBreak(5.0, "hedge")), m, p)
    c.ok("비용 항목이 break 없는 거래와 같다", h0.costs == base.costs)
    h2 = run(deal(m, MutualBreak(5.0, "hedge")), m, pc)
    c.ok("재헤지 비용 = 해지 비용과 같은 식", rel(h2.costs["Mutual Break (재헤지)"], cl2.costs["Mutual Break (헤지 해지)"]) < 1e-12)
    hb = run(deal(m, None, "hedge"), m, p)
    hh = run(deal(m, MutualBreak(5.0, "hedge"), "hedge"), m, p)
    c.ok("수수료가 헤지 다리면 정산 때 남은 수수료를 받아 미수에 묶인 자본이 줄어든다",
         hh.costs["KVA (미수에 묶인 자본)"] < hb.costs["KVA (미수에 묶인 자본)"] and hh.day1 == hb.day1)

    print("M6 손익분기·은행간 고객")
    be = breakeven(d_both, m, p, base=both)
    c.ok("손익분기가 수렴한다 (break 없는 거래보다 작은 폭)", be.converged and be.extra < breakeven(deal(m), m, p, base=base).extra,
         f"{be.extra * 1e4:.4f}bp")
    rb = run(deal(m, MutualBreak(5.0, "both"), client=BANK), m, p)
    rb0 = run(deal(m, None, client=BANK), m, p)
    c.ok("VM·IM 은행 고객: E/L은 MPOR 손실만(M40, break 없는 같은 고객보다 작다), 정산 뒤 자본 0",
         0 < rb.costs.get("E/L (고객)", 0.0) < rb0.costs.get("E/L (고객)", 0.0)
         and all(np.all(rb.capital[k][a == 0.0] == 0.0) for k in rb.capital))

    print("M7 다른 상품")
    fx = Trade([Leg("USD", 1e7, "receive"), Leg("KRW", 1e7 * m.spot_quote["USD"], "pay")], 2.0, "FXFWD")
    d_fx = build_deal(fx, CORP, DEALER, hedge=market_hedge(fx, m, DEALER), fee=1.0, mutual_break=MutualBreak(1.0, "client"))
    c.ok("FX 선도: 지급일이 없으면 정산 시점 = N년", break_time(d_fx, m) == 1.0)
    r_fx = run(d_fx, m, p)
    c.ok("FX 선도: 정산 뒤 자본 0", all(np.all(r_fx.capital[k][r_fx.times > 1.2] == 0.0) for k in r_fx.capital))
    irs = Trade([Leg("KRW", 1e11, "receive", rate=0.035, freq=4, discount="local"),
                 Leg("KRW", 1e11, "pay", kind="float", freq=4, discount="local")], 5.0, "IRS")
    ccp = Counterparty("CCP", 0.02, 0.0, 0.0, 0.6, CSA(vm=True, ccy="KRW", ccp=True, reg_mpor_days=10), interbank=True)
    r_irs = run(build_deal(irs, CORP, ccp, hedge=market_hedge(irs, m, ccp), fee=5.0, mutual_break=MutualBreak(3.0, "client")), m, p)
    c.ok("원화 IRS·CCP 헤지: 고객 정산이면 CCP 헤지도 해지 (딜러 자본 정산 뒤 0)",
         all(np.all(r_irs.capital[k][r_irs.times > 3.3] == 0.0) for k in r_irs.capital if k.startswith("딜러")))

    print("M8 거부")
    for why, d in (("만기 이후", deal(m, MutualBreak(10.0, "both"))),
                   ("콜러블", build_deal(replace(irs, call=CallSpec(1.0, 1)), CORP, DEALER, fee=5.0,
                                       mutual_break=MutualBreak(3.0, "both")))):
        try:
            run(d, m, p)
            c.ok(f"{why} 거부", False)
        except ValueError:
            c.ok(f"{why} 거부", True)


if __name__ == "__main__":
    if not SNAPSHOT.exists():
        sys.exit(snapshot_guide(SNAPSHOT))
    mask_checks()
    engine_checks(load())
    c.finish()
