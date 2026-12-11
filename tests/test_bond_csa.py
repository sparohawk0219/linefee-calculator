"""채권 VM 담보 (M37) 단정: SA-CCR 담보차감률, 채권 담보 조달 스프레드, 연도별 손익. 스냅샷 필요.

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
    c.ok("V = -X도 RC = h X로 같다 (양방향 채권)", rel(ead[1, 0], want) < 1e-12 and ead[0, 1] == ead[1, 1])
    c.ok("마지막 지급 노드는 RC만 남는다 (add-on 0)", rel(ead[0, 2], 1.4 * H * x) < 1e-12)
    # 받은 IM: NICA > h|V|면 RC 0, 승수 = 0.05 + 0.95 exp((h|V| - NICA) / (1.9 AddOn))
    im = np.full(3, 5e9)
    bim = CSA(vm=True, im=True, vm_collateral="bond")
    nica = 5e9 * (1 - bim.im_haircut)
    ead2 = sa_ccr_ead(v, tr, times, fx, bim, im, end, vm_haircut=H)
    mult = 0.05 + 0.95 * np.exp((H * x - nica) / (1.9 * addon))
    c.ok("NICA > h|V|: RC 0, 승수 = 0.05 + 0.95 exp((h|V| - NICA) / (1.9 AddOn))",
         rel(ead2[0, 0], 1.4 * mult * addon) < 1e-12 and rel(ead2[1, 0], 1.4 * mult * addon) < 1e-12,
         f"승수 {mult:.6f}")
    c.ok("NICA > h|V|: 마지막 노드 EAD 0", ead2[0, 2] == 0.0)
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
    d_cash, d_bond = deal_for(m, cash, dealer), deal_for(m, bond, dealer)

    print("B3 거래일 노드: 신용 자본[0] = 1.4 (h|V(0)| + AddOn(0)) x RW x 13%")
    rb = run(d_bond, m, p)
    addon0 = FX_SF * 1e8 * m.spot["USD"] * 1.5 * np.sqrt(10 / 250)
    want = 1.4 * (H * abs(rb.v0_client) + addon0) * 0.30 * p.capital_ratio
    got = rb.capital["고객 신용"][0]
    c.ok("채권 고객 신용 자본[0] (승수 1)", rel(got, want) < 1e-9, f"{got:,.0f} / {want:,.0f}, 상대 {rel(got, want):.1e}")
    rc_ = run(d_cash, m, p)
    want_c = 1.4 * addon0 * 0.30 * p.capital_ratio
    c.ok("현금 고객 신용 자본[0] = 1.4 AddOn(0) x RW x 13% (RC 0)", rel(rc_.capital["고객 신용"][0], want_c) < 1e-9)
    c.ok("채권 고객의 신용·CVA 자본이 현금보다 크다 (RC = h|V|)",
         rb.costs["KVA (고객 신용)"] > rc_.costs["KVA (고객 신용)"]
         and rb.costs["KVA (고객 CVA)"] > rc_.costs["KVA (고객 CVA)"])

    print("B4 스프레드 0: 현금 VM과 조달·첫날 가치 비트 동일, FVA (채권 담보) = 0")
    for fba in (True, False):
        pp = replace(p, recognise_fba=fba)
        rb0, rc0 = run(d_bond, m, pp), run(d_cash, m, pp)
        tag = "FBA 인정" if fba else "FBA 불인정"
        c.ok(f"{tag}: FVA (조달) 비트 동일", rb0.costs["FVA (조달)"] == rc0.costs["FVA (조달)"],
             f"{rb0.costs['FVA (조달)']:,.2f}")
        c.ok(f"{tag}: FVA (채권 담보) = 0 (키는 있음)", rb0.costs.get("FVA (채권 담보)") == 0.0)
        c.ok(f"{tag}: 현금 고객에는 FVA (채권 담보) 키가 없다, Run 채권 필드 None",
             "FVA (채권 담보)" not in rc0.costs and rc0.ftp_bond is None and rc0.fund_bond_expected is None)
        c.ok(f"{tag}: v0·조달 필요액 비트 동일", rb0.v0_client == rc0.v0_client and rb0.v0_hedge == rc0.v0_hedge
             and np.array_equal(rb0.fund_expected, rc0.fund_expected) and np.array_equal(rb0.fund_need, rc0.fund_need))
    c.ok("다리 할인도 현금 VM과 같다 (M24)", [l.discount for l in d_bond.client_trade.legs]
         == [l.discount for l in d_cash.client_trade.legs] == ["csa", "csa"])

    print("B5 스프레드 10bp, FBA 인정: 10bp x sum 선도가치(고객) x D x 사다리꼴")
    p10 = replace(p, bond_funding_spread=0.0010)
    r10 = run(d_bond, m, p10)
    fwd = trade_forward_value(d_bond.client_trade, m, r10.times)
    want = float((fwd * m.disc["KRW"].df(r10.times) * trap(r10.times)).sum() * 0.0010)
    got = r10.costs["FVA (채권 담보)"]
    c.ok("FVA (채권 담보) 해석적", rel(got, want) < 1e-9, f"{got:,.2f} / {want:,.2f}")
    c.ok("FVA (조달)은 스프레드 0과 같다", r10.costs["FVA (조달)"] == rb.costs["FVA (조달)"])
    c.ok("순마진 차이 = FVA (채권 담보)", rel(rb.net - r10.net, got) < 1e-6)

    print("B6 스프레드 10bp, FBA 불인정: 평균 max(V 경로, 0) @ (D x 사다리꼴 x 10bp), 20bp = 2 x 10bp")
    pn10 = replace(p10, recognise_fba=False)
    rn10 = run(d_bond, m, pn10)
    rn20 = run(d_bond, m, replace(pn10, bond_funding_spread=0.0020))
    ends = [m.end_time(t) for t in (d_bond.client_trade, d_bond.hedge_trade)]
    s = simulate(m, d_bond.client_trade.currencies | d_bond.hedge_trade.currencies, max(ends), pn10)
    v = trade_value_paths(d_bond.client_trade, m, s)
    want = float((np.maximum(v, 0) @ (m.disc["KRW"].df(s.times) * trap(s.times) * 0.0010)).mean())
    got = rn10.costs["FVA (채권 담보)"]
    c.ok("FVA (채권 담보) 시뮬레이션 (같은 시드)", rel(got, want) < 1e-9, f"{got:,.2f} / {want:,.2f}")
    c.ok("20bp = 2 x 10bp", rel(rn20.costs["FVA (채권 담보)"], 2 * got) < 1e-9)
    c.ok("불인정 >= 인정 (양수 부분만)", got >= r10.costs["FVA (채권 담보)"] - 1e-6)

    print("B7 연도별 손익: FVA 비용 합 - 현금 몫 = 채권 몫 구간 합 x 스프레드")
    for rr, tag in ((r10, "인정"), (rn10, "불인정")):
        t, dt = rr.times, np.diff(rr.times)
        b = rr.fund_expected if rr.params.recognise_fba else rr.fund_need
        bb = rr.fund_bond_expected if rr.params.recognise_fba else rr.fund_bond_need
        cash_part = float(((b[:-1] + b[1:]) / 2 * dt * rr.ftp).sum())
        bond_part = float(((bb[:-1] + bb[1:]) / 2 * dt).sum() * 0.0010)
        tot = -sum(row["FVA 비용"] for row in annual_pnl(rr))
        c.ok(f"FBA {tag}: 채권 몫", rel(tot - cash_part, bond_part) < 1e-9, f"{(tot - cash_part):,.2f} / {bond_part:,.2f}")
    # 채권 상대가 없으면 이전 식과 비트 동일
    t, dt = rc_.times, np.diff(rc_.times)
    seg = (rc_.fund_expected[:-1] + rc_.fund_expected[1:]) / 2 * dt * rc_.ftp
    years = max(1, int(np.ceil(t[-1] - 0.05)))
    year_of = np.minimum(np.floor(t[:-1] + 1e-9), years - 1)
    old = [-float(seg[year_of == y].sum()) for y in range(years)]
    c.ok("채권 상대 없음: FVA 비용 = 이전 식 (비트 동일)", [row["FVA 비용"] for row in annual_pnl(rc_)] == old)


if __name__ == "__main__":
    if not SNAPSHOT.exists():
        sys.exit(snapshot_guide(SNAPSHOT))
    sa_ccr_hand()
    engine_checks(load())
    c.finish()
