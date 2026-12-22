"""채권 VM 담보 (M37) 단정: 신용은 담보 인정(SA-CCR 담보차감률, 기본 0), 조달은 무담보와 같음. 스냅샷 필요.

python -m tests.test_bond_csa
스냅샷 날짜에 묶인 절대값은 단정하지 않는다 (손계산·같은 난수의 독립 계산·대칭으로 단정).
"""
import sys
from dataclasses import replace

import numpy as np

from linefee.engine import simulate, trade_forward_value, trade_value_paths
from linefee.market import SNAPSHOT, load, snapshot_guide
from linefee.pricing import annual_pnl, run
from linefee.regcap import FX_SF, sa_ccr_ead
from linefee.trade import BA_CVA_RW, CSA, BankParams, Counterparty, Leg, Trade, build_deal, vm_haircut
from tests._check import Checker

c = Checker()
FIN = "금융기관(정부보증 금융 포함)"
H = 0.04


def rel(a, b):
    return abs(a - b) / max(abs(b), 1e-300)


def sa_ccr_hand():
    print("B2 sa_ccr_ead 손계산 (작은 배열)")
    tr = Trade([Leg("KRW", 1.4e11, "receive", rate=0.03, freq=4),
                Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 5.0)
    times = np.array([0.0, 1.0, 2.0])
    end = 2.0
    fx = {"KRW": np.ones((2, 3)), "USD": np.full((2, 3), 1400.0)}
    x = 3e9
    v = np.array([[x, x, x], [-x, -x, -x]])
    mf = 1.5 * np.sqrt(10 / 250)
    addon = FX_SF * 1e8 * 1400.0 * mf      # t < end 노드의 add-on (승수 전)
    bond = CSA(vm=True, vm_collateral="bond")
    ead = sa_ccr_ead(v, tr, times, fx, bond, np.zeros(3), end, vm_haircut=H)
    want = 1.4 * (H * x + addon)          # 승수 1 (초과담보 h|V| >= 0)
    c.ok("V = +X: EAD = 1.4 (h X + AddOn)", rel(ead[0, 0], want) < 1e-12, f"{ead[0, 0]:.6e} / {want:.6e}")
    c.ok("V = -X: 낸 채권은 질권(소유권 유지)이라 RC 0, 승수 1 → EAD = 1.4 AddOn",
         rel(ead[1, 0], 1.4 * addon) < 1e-12 and ead[1, 1] == ead[1, 0])
    c.ok("마지막 지급 노드는 RC만 남는다 (add-on 0)", rel(ead[0, 2], 1.4 * H * x) < 1e-12)
    c.ok("V = -X 마지막 지급 노드 EAD 0 (낸 채권 RC 없음)", ead[1, 2] == 0.0)
    # 받은 IM: NICA > h max(V, 0)면 RC 0, 승수 = 0.05 + 0.95 exp((h max(V, 0) - NICA) / (1.9 AddOn))
    im = np.full(3, 5e9)
    bim = CSA(vm=True, im=True, vm_collateral="bond")
    nica = 5e9 * (1 - bim.im_haircut)
    ead2 = sa_ccr_ead(v, tr, times, fx, bim, im, end, vm_haircut=H)
    mult = 0.05 + 0.95 * np.exp((H * x - nica) / (1.9 * addon))
    mult_n = 0.05 + 0.95 * np.exp(-nica / (1.9 * addon))   # V = -X: 낸 채권은 초과담보 없음
    c.ok("NICA > h max(V, 0): RC 0, 승수 = 0.05 + 0.95 exp((h max(V, 0) - NICA) / (1.9 AddOn))",
         rel(ead2[0, 0], 1.4 * mult * addon) < 1e-12 and rel(ead2[1, 0], 1.4 * mult_n * addon) < 1e-12,
         f"승수 {mult:.6f} / {mult_n:.6f}")
    c.ok("NICA > h max(V, 0): 마지막 노드 EAD 0", ead2[0, 2] == 0.0)
    # h = 0인 채권 = 현금 (비트 동일)
    for csa_b, csa_c, imr in ((bond, CSA(vm=True), np.zeros(3)), (bim, CSA(vm=True, im=True), im)):
        e_b = sa_ccr_ead(v, tr, times, fx, csa_b, imr, end, vm_haircut=0.0)
        e_c = sa_ccr_ead(v, tr, times, fx, csa_c, imr, end)
        c.ok(f"h = 0 채권 = 현금 비트 동일 (IM {'있음' if csa_c.im else '없음'})", np.array_equal(e_b, e_c))
    c.ok("vm_haircut: 현금·무담보 0, 채권은 파라미터, CSA 값 우선",
         vm_haircut(CSA(vm=True), BankParams()) == 0.0 and vm_haircut(CSA(), BankParams()) == 0.0
         and vm_haircut(bond, BankParams(bond_vm_haircut=0.07)) == 0.07
         and vm_haircut(CSA(vm=True, vm_collateral="bond", vm_haircut=0.02), BankParams()) == 0.02)
    for kw, why in ((dict(vm_collateral="bond"), "VM 없음"), (dict(vm=True, ccp=True, vm_collateral="bond"), "CCP"),
                    (dict(vm=True, vm_collateral="gold"), "종류 오류"),
                    (dict(vm=True, vm_collateral="bond", vm_haircut=1.0), "차감률 1")):
        try:
            CSA(**kw)
            c.ok(f"CSA 값 검사: {why} 거부", False)
        except ValueError:
            c.ok(f"CSA 값 검사: {why} 거부", True)
    c.ok("BankParams.problems: 채권 담보차감률 0 <= h < 1", BankParams(bond_vm_haircut=1.0).problems() != []
         and BankParams(bond_vm_haircut=-0.01).problems() != [] and BankParams(bond_vm_haircut=0.0).problems() == [])


def deal_for(m, client, dealer, fee=10.0):
    """5년 USD/KRW CCS BTB (고객 다리 라인피 fee bp). 은행 KRW 고정 수취 / USD SOFR 지급."""
    tr = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive", rate=0.03, freq=4),
                Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 5.0)
    return build_deal(tr, client, dealer, fee_location="client", fee=fee)


def trap(times):
    w = np.zeros_like(times)
    d = np.diff(times)
    w[:-1] += d / 2
    w[1:] += d / 2
    return w


def engine_checks(m):
    p = BankParams(n_paths=2000)
    dealer = Counterparty("헤지 딜러", 0.20, BA_CVA_RW[FIN][0], 0.0003, 0.6, CSA(vm=True, im=True))
    cash = Counterparty("보험사 H", 0.30, BA_CVA_RW[FIN][0], 0.0005, 0.6, CSA(vm=True))
    bond = replace(cash, csa=CSA(vm=True, vm_collateral="bond"))
    unsec = replace(cash, csa=CSA())
    d_cash, d_bond, d_unsec = deal_for(m, cash, dealer), deal_for(m, bond, dealer), deal_for(m, unsec, dealer)
    c.ok("다리 할인: 채권 = 현금 VM (M24), 통화스왑 무담보도 같은 USD 담보 커브",
         [l.discount for l in d_bond.client_trade.legs] == [l.discount for l in d_cash.client_trade.legs]
         == [l.discount for l in d_unsec.client_trade.legs] == ["csa", "csa"])
    c.ok("기본 채권 VM 담보차감률 0", BankParams().bond_vm_haircut == 0.0)

    print("B3 신용: h = 0(기본)이면 현금 VM과 비트 동일, h = 4%면 신용 자본[0] = 1.4 (h max(V(0), 0) + AddOn(0)) x RW x 13%")
    for fba in (True, False):
        pp = replace(p, recognise_fba=fba)
        rb, rc_ = run(d_bond, m, pp), run(d_cash, m, pp)
        same = all(np.array_equal(rb.capital[k], rc_.capital[k]) for k in rc_.capital) and rb.capital.keys() == rc_.capital.keys()
        c.ok(f"FBA {'인정' if fba else '불인정'}: h = 0 신용·CVA 자본 경로, KVA 항목, 미수에 묶인 자본 = 현금 VM (비트 동일)",
             same and all(rb.costs[k] == rc_.costs[k] for k in rc_.costs if k.startswith("KVA"))
             and np.array_equal(rb.tied_capital, rc_.tied_capital))
        c.ok(f"FBA {'인정' if fba else '불인정'}: 채권 고객 E/L = 현금 VM 고객 E/L (MPOR 손실만, M40)",
             abs(rb.costs.get("E/L (고객)", 0.0) - rc_.costs.get("E/L (고객)", 0.0)) < 1e-6)
    r4 = run(d_bond, m, replace(p, bond_vm_haircut=H))
    addon0 = FX_SF * 1e8 * m.spot["USD"] * 1.5 * np.sqrt(10 / 250)
    want = 1.4 * (H * max(r4.v0_client, 0.0) + addon0) * 0.30 * p.capital_ratio
    got = r4.capital["고객 신용"][0]
    c.ok("h = 4%: 채권 고객 신용 자본[0] (승수 1)", rel(got, want) < 1e-9, f"{got:,.0f} / {want:,.0f}, 상대 {rel(got, want):.1e}")
    rc0 = run(d_cash, m, p)
    c.ok("현금 고객 신용 자본[0] = 1.4 AddOn(0) x RW x 13% (RC 0)",
         rel(rc0.capital["고객 신용"][0], 1.4 * addon0 * 0.30 * p.capital_ratio) < 1e-9)
    c.ok("h = 4%면 신용·CVA KVA가 h = 0보다 크다", r4.costs["KVA (고객 신용)"] > rc0.costs["KVA (고객 신용)"]
         and r4.costs["KVA (고객 CVA)"] > rc0.costs["KVA (고객 CVA)"])

    print("B4 조달: 채권 VM 고객 = 같은 거래의 무담보 고객 (FVA·조달 필요·연도별 손익 비트 동일)")
    for fba in (True, False):
        pp = replace(p, recognise_fba=fba)
        for h in (0.0, H):
            rb, ru = run(d_bond, m, replace(pp, bond_vm_haircut=h)), run(d_unsec, m, pp)
            tag = f"FBA {'인정' if fba else '불인정'}, h {h:.0%}"
            c.ok(f"{tag}: FVA (조달) 비트 동일", rb.costs["FVA (조달)"] == ru.costs["FVA (조달)"],
                 f"{rb.costs['FVA (조달)']:,.2f}")
            c.ok(f"{tag}: 조달 필요 E[B]·E[max(B,0)]·E[max(-B,0)]·스프레드 비트 동일",
                 np.array_equal(rb.fund_expected, ru.fund_expected) and np.array_equal(rb.fund_need, ru.fund_need)
                 and np.array_equal(rb.fund_surplus, ru.fund_surplus) and rb.ftp == ru.ftp)
            c.ok(f"{tag}: 연도별 손익 FVA 비용 비트 동일", [x["FVA 비용"] for x in annual_pnl(rb)]
                 == [x["FVA 비용"] for x in annual_pnl(ru)])
            c.ok(f"{tag}: 채권 전용 비용 항목 없음", not any("채권" in k for k in rb.costs))
        c.ok(f"FBA {'인정' if fba else '불인정'}: v0 = 현금 VM", rb.v0_client == run(d_cash, m, pp).v0_client)
    rb, rc_ = run(d_bond, m, p), run(d_cash, m, p)
    c.ok("채권 VM 고객의 FVA는 현금 VM보다 크다 (고객 시가 > 0이 조달 필요에 들어감)",
         rb.costs["FVA (조달)"] > rc_.costs["FVA (조달)"])

    print("B5 FBA 인정: FVA = s x sum (선도가치(고객) - G) x D x 사다리꼴 (해석적, 독립 계산)")
    from linefee.engine import remaining_value_ratio
    from linefee.pricing import _solve_leg
    side, idx = _solve_leg(d_bond)
    tr = d_bond.client_trade
    g = (rb.v0_client + rb.v0_hedge) * remaining_value_ratio(tr.legs[idx], tr, m, rb.times)
    fwd = trade_forward_value(tr, m, rb.times)
    want = float(((fwd - g) * m.disc["KRW"].df(rb.times) * trap(rb.times)).sum() * p.ftp_for("USD"))
    c.ok("FVA (조달)", rel(rb.costs["FVA (조달)"], want) < 1e-9, f"{rb.costs['FVA (조달)']:,.2f} / {want:,.2f}")

    print("B6 FBA 불인정: FVA = 평균 max(V_고객 경로 - G, 0) @ (D x 사다리꼴 x s) (같은 시드 독립 시뮬레이션)")
    pn = replace(p, recognise_fba=False)
    rn = run(d_bond, m, pn)
    ends = [m.end_time(t) for t in (d_bond.client_trade, d_bond.hedge_trade)]
    s = simulate(m, d_bond.client_trade.currencies | d_bond.hedge_trade.currencies, max(ends), pn)
    v = trade_value_paths(tr, m, s)
    want = float((np.maximum(v - g[None, :], 0) @ (m.disc["KRW"].df(s.times) * trap(s.times) * p.ftp_for("USD"))).mean())
    c.ok("FVA (조달)", rel(rn.costs["FVA (조달)"], want) < 1e-9, f"{rn.costs['FVA (조달)']:,.2f} / {want:,.2f}")


if __name__ == "__main__":
    if not SNAPSHOT.exists():
        sys.exit(snapshot_guide(SNAPSHOT))
    sa_ccr_hand()
    engine_checks(load())
    c.finish()
