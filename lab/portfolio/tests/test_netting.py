"""상계 집합 원가 비교 모듈 (lab.portfolio.netting) 검증.

    python -m lab.portfolio.tests.test_netting


1. 거래 1건: 상계 집합 = 건별 = pricing.run의 고객 쪽 항목 (같은 경로, 공공기관 RW 0·기본내부등급법 기업, 통화스왑·FX 선도)
2. 같은 거래 2건 = 1건 x 2 (가치·RC·AddOn이 모두 2배, 승수·유효만기 그대로)
3. 정반대 두 거래: 가치 합 0, AddOn 0 → 원가 0
4. E/L·기대 EAD는 상계 집합 ≤ 건별 합, 같은 통화쌍 반대 방향은 AddOn이 상계된다.
   CVA KVA는 만기가 다르면 건별 합보다 클 수 있다 (BA-CVA 유효만기 = 명목 가중 평균, M x DF(M) 오목). 만기가 같으면 ≤
5. 반대 방향 신규 거래의 증분 원가 < 0, 같은 방향 신규 거래 E/L 증분 ≤ 건별
6. 지원 범위 밖(IRS, 담보 고객)은 거부
7. 공유 격자 간격은 가장 짧은 거래에 맞춰 줄고, 거래의 마지막 지급 노드는 단독 계산과 같은 규칙(RC만, M = 0)
8. 채권 VM 고객(IM 없음): 1건 = pricing.run, 2건 = 2배, 정반대 = 0, 집합 E/L·기대 EAD <= 건별 합
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from lab.portfolio import netting as pf  # noqa: E402
from linefee.market import SNAPSHOT, load, snapshot_guide  # noqa: E402
from linefee.pricing import market_hedge, par_client, run  # noqa: E402
from linefee.trade import BA_CVA_RW, CSA, BankParams, Counterparty, Leg, Trade, build_deal  # noqa: E402
from tests._check import Checker  # noqa: E402

PUB = "지방정부·정부보증 비금융·공공기관"
CORP = "소재·에너지·산업재·농업·제조·광업"
FIN = "금융기관(정부보증 금융 포함)"
P = BankParams(n_paths=2000)
PUBLIC = Counterparty("가상 공사", 0.0, BA_CVA_RW[PUB][0], 0.0003, 0.6, CSA())
CORP_IRB = Counterparty("가상 기업", 0.0, BA_CVA_RW[CORP][0], 0.002, 0.6, CSA(), irb=True)
DEALER = Counterparty("가상 딜러", 0.2, BA_CVA_RW[FIN][0], 0.0, 0.6, CSA(vm=True, im=True))


def ccs(m, ccy, notional, mat, recv_krw=True, spot=None):
    """은행 원화 고정 수취(recv_krw) 또는 지급 / 외화 고정. 원화 명목 = 외화 명목 x spot (없으면 오늘 환율). 원화 금리는 시장가."""
    k = notional * (spot or m.spot_quote[ccy])
    d = ("receive", "pay") if recv_krw else ("pay", "receive")
    t = Trade([Leg("KRW", k, d[0], rate=0.03), Leg(ccy, notional, d[1], rate=0.02)], float(mat))
    return par_client(t, m)


def fxfwd(m, notional, mat):
    t = Trade([Leg("KRW", notional * m.spot_quote["USD"], "receive"), Leg("USD", notional, "pay")], float(mat), "FXFWD")
    return par_client(t, m)


def deal(m, tr, client=PUBLIC):
    return build_deal(tr, client, DEALER, hedge=market_hedge(tr, m), fee_location="client", fee=0.0)


def rel(a, b):
    return abs(a - b) / max(abs(b), 1.0)


def main():
    if not SNAPSHOT.exists():
        sys.exit(snapshot_guide(SNAPSHOT))
    c = Checker()
    m = load()

    print("1. 거래 1건: 상계 집합 = 건별 = pricing.run")
    for label, tr, cl in [("공공기관 USD/KRW 5년", ccs(m, "USD", 1e8, 5), PUBLIC),
                          ("기본내부등급법 기업 USD/KRW 5년", ccs(m, "USD", 1e8, 5), CORP_IRB),
                          ("공공기관 FX 선도 1년", fxfwd(m, 1e8, 1), PUBLIC)]:
        d = deal(m, tr, cl)
        st = pf.setting([("a", d)], m, P)
        nk, nt = pf.naked_costs(st, "a"), pf.netted_costs(st, ["a"])
        r = run(d, m, P).costs
        for k in pf.ITEMS:
            want = r.get(k, 0.0)
            c.ok(f"{label} {k}: 건별 = run", rel(nk[k], want) < 1e-9, f"{nk[k]:.0f} vs {want:.0f}")
            c.ok(f"{label} {k}: 상계 집합 = 건별", rel(nt[k], nk[k]) < 1e-9, f"{nt[k]:.0f}")

    print("2. 같은 거래 2건 = 1건 x 2")
    tr = ccs(m, "USD", 1e8, 10)
    st = pf.setting([("a", deal(m, tr)), ("b", deal(m, tr))], m, P)
    one, two = pf.naked_costs(st, "a"), pf.netted_costs(st, ["a", "b"])
    for k in pf.ITEMS:
        c.ok(f"{k}: 2건 = 2 x 1건", rel(two[k], 2 * one[k]) < 1e-9, f"{two[k]:.0f} vs {2 * one[k]:.0f}")

    print("3. 정반대 두 거래 → 0")
    tr = ccs(m, "USD", 1e8, 10)
    st = pf.setting([("a", deal(m, tr)), ("b", deal(m, tr.mirrored()))], m, P)
    net = pf.netted_costs(st, ["a", "b"])
    nk = pf.naked_costs(st, "a")
    c.ok("가치 합 0, AddOn 0 → 원가 합 0", pf.total(net) < 1e-6 * pf.total(nk), f"{pf.total(net):.3g}")

    print("4. 상계 집합 <= 건별 합, 같은 통화쌍 반대 방향 AddOn 상계")
    trades = [("usd5", ccs(m, "USD", 1e8, 5)), ("usd10", ccs(m, "USD", 1e8, 10)), ("jpy30", ccs(m, "JPY", 1e10, 30)),
              ("usd7_rev", ccs(m, "USD", 5e7, 7, recv_krw=False))]
    st = pf.setting([(n, deal(m, t)) for n, t in trades], m, P)
    for names in (["usd5", "usd10"], ["usd5", "jpy30"], ["usd10", "usd7_rev"], [n for n, _ in trades]):
        cmp_ = pf.compare(st, names)
        k = "E/L (고객)"
        c.ok(f"{'+'.join(names)}: E/L 상계 <= 건별 합", cmp_["netted"][k] <= cmp_["naked_sum"][k] * (1 + 1e-12),
             f"{cmp_['netted'][k] / 1e8:.4f}억 vs {cmp_['naked_sum'][k] / 1e8:.4f}억")
        _, ead_n, _, end_n = pf.netting_ead(st, names)
        ead_k = sum(pf.naked_costs(st, n)["EAD"] for n in names)
        c.ok(f"{'+'.join(names)}: 기대 EAD 상계 <= 건별 합 (모든 시점)",
             bool(np.all((ead_n + end_n).mean(axis=0) <= ead_k * (1 + 1e-9) + 1.0)))
    # BA-CVA 유효만기 = 명목 가중 평균. M x DF(M)이 오목이라 만기가 다른 같은 방향 거래를 묶으면 CVA 자본이 건별 합보다 클 수 있다
    cmp_ = pf.compare(st, ["usd5", "jpy30"])
    c.ok("만기 5년 + 30년 같은 방향: CVA KVA 상계 > 건별 합 (유효만기 평균 효과)",
         cmp_["netted"]["KVA (고객 CVA)"] > cmp_["naked_sum"]["KVA (고객 CVA)"])
    st_same = pf.setting([("u", deal(m, ccs(m, "USD", 1e8, 10))), ("j", deal(m, ccs(m, "JPY", 1e10, 10)))], m, P)
    cmp_ = pf.compare(st_same, ["u", "j"])
    c.ok("만기가 같으면 CVA KVA 상계 <= 건별 합", cmp_["netted"]["KVA (고객 CVA)"] <= cmp_["naked_sum"]["KVA (고객 CVA)"] * (1 + 1e-12),
         f"{cmp_['netted']['KVA (고객 CVA)'] / 1e8:.3f}억 vs {cmp_['naked_sum']['KVA (고객 CVA)'] / 1e8:.3f}억")
    _, ead_sum, _, end_sum = pf.netting_ead(st, ["usd10", "usd7_rev"])
    ead_naked = sum(pf.naked_costs(st, n)["EAD"] for n in ("usd10", "usd7_rev"))
    c.ok("같은 통화쌍 반대 방향: t=0 EAD < 건별 합", ead_sum.mean(axis=0)[0] < 0.8 * ead_naked[0],
         f"{ead_sum.mean(axis=0)[0] / 1e8:.1f}억 vs {ead_naked[0] / 1e8:.1f}억")
    _, ead_x, _, end_x = pf.netting_ead(st, ["usd5", "jpy30"])
    ead_xn = sum(pf.naked_costs(st, n)["EAD"] for n in ("usd5", "jpy30"))
    c.ok("다른 통화쌍 같은 방향: t=0 EAD = 건별 합 (헤징셋 간 상계 없음, 가치 모두 0 근처)",
         rel(ead_x.mean(axis=0)[0], ead_xn[0]) < 0.02, f"{ead_x.mean(axis=0)[0] / 1e8:.1f}억 vs {ead_xn[0] / 1e8:.1f}억")

    print("5. 증분 원가")
    inc_rev = pf.incremental(st, ["usd5", "usd10", "jpy30"], "usd7_rev")
    c.ok("반대 방향 신규: 증분 < 0 < 건별", inc_rev["incremental"]["합계"] < 0 < inc_rev["naked"]["합계"],
         f"{inc_rev['incremental']['합계'] / 1e8:.3f}억 vs {inc_rev['naked']['합계'] / 1e8:.3f}억")
    inc_same = pf.incremental(st, ["usd5", "usd10"], "jpy30")
    k = "E/L (고객)"
    c.ok("같은 방향 신규: E/L 증분 <= 건별", inc_same["incremental"][k] <= inc_same["naked"][k] * (1 + 1e-12),
         f"{inc_same['incremental'][k] / 1e8:.4f}억 vs {inc_same['naked'][k] / 1e8:.4f}억")
    empty = pf.incremental(st, [], "usd5")
    c.ok("빈 북에 신규 = 건별", rel(empty["incremental"]["합계"], empty["naked"]["합계"]) < 1e-9)

    print("6. 지원 범위 밖 거부")
    irs = Trade([Leg("KRW", 1e10, "receive", rate=0.03, discount="local"),
                 Leg("KRW", 1e10, "pay", kind="float", discount="local")], 5.0, "IRS")
    for label, bad in [("IRS", [("x", build_deal(irs, PUBLIC, DEALER))]),
                       ("IM 고객", [("x", deal(m, ccs(m, "USD", 1e8, 5),
                                                 Counterparty("IM 고객", 0.2, 0.05, 0.001, 0.6, CSA(vm=True, im=True))))]),
                       ("고객 둘", [("x", deal(m, ccs(m, "USD", 1e8, 5))), ("y", deal(m, ccs(m, "USD", 1e8, 5), CORP_IRB))])]:
        try:
            pf.check_deals(bad)
            c.ok(f"{label} 거부", False)
        except ValueError as e:
            c.ok(f"{label} 거부", True, str(e))
    print("7. 공유 격자와 마지막 지급 노드")
    st = pf.setting([("long", deal(m, ccs(m, "USD", 1e8, 10))), ("fwd", deal(m, fxfwd(m, 1e8, 1)))], m, P)
    dt = float(np.diff(st.times).max())
    c.ok("1년 선도가 있으면 격자 간격 <= 선도 만기 / 20", dt <= st.ends["fwd"] / 20 + 1e-9, f"dt {dt:.4f}")
    _, ead_b, m_b, end_b = pf.netting_ead(st, ["long", "fwd"])
    _, ead_l, m_l, end_l = pf.netting_ead(st, ["long"])
    after = st.times > st.ends["fwd"] + 1e-9
    c.ok("선도 만기 뒤: 상계 집합 EAD·유효만기 = 장기 거래만", bool(np.allclose(ead_b[:, after], ead_l[:, after])
                                                          and np.allclose(m_b[:, after], m_l[:, after])))
    at = np.abs(st.times - st.ends["fwd"]) <= 1e-9
    if at.any():
        c.ok("선도 마지막 지급 노드: 선도 RC는 따로 (1.4 x max(V, 0)), 집합 유효만기는 장기 거래만",
             bool(np.allclose(end_b[:, at], 1.4 * np.maximum(st.values["fwd"][:, at], 0))
                  and np.allclose(m_b[:, at], m_l[:, at])))
    print("8. 채권 VM 고객")
    ins = Counterparty("채권 VM 보험사", 0.0, BA_CVA_RW[FIN][0], 0.0005, 0.6,
                       CSA(vm=True, vm_collateral="bond", vm_haircut=0.02), irb=True, irb_lgd=0.45)
    rev = lambda n, t: ccs(m, "USD", n, t, recv_krw=False)   # 보험사: 당행 외화 수취 / 원화 지급
    for label, tr in [("USD/KRW 5년", rev(1e8, 5)), ("USD/KRW 10년", rev(1e8, 10))]:
        d = deal(m, tr, ins)
        st = pf.setting([("a", d)], m, P)
        nk, nt = pf.naked_costs(st, "a"), pf.netted_costs(st, ["a"])
        r = run(d, m, P).costs
        for k in pf.ITEMS:
            want = r.get(k, 0.0)
            c.ok(f"채권 VM {label} {k}: 건별 = run", rel(nk[k], want) < 1e-9, f"{nk[k]:.0f} vs {want:.0f}")
            c.ok(f"채권 VM {label} {k}: 상계 집합 = 건별", rel(nt[k], nk[k]) < 1e-9, f"{nt[k]:.0f}")
    tr = rev(1e8, 5)
    st = pf.setting([("a", deal(m, tr, ins)), ("b", deal(m, tr, ins)), ("c", deal(m, tr.mirrored(), ins)),
                     ("d", deal(m, rev(1e8, 10), ins)), ("e", deal(m, ccs(m, "JPY", 1e10, 3, recv_krw=False), ins))], m, P)
    one, two = pf.naked_costs(st, "a"), pf.netted_costs(st, ["a", "b"])
    for k in pf.ITEMS:
        c.ok(f"채권 VM {k}: 2건 = 2 x 1건", rel(two[k], 2 * one[k]) < 1e-9)
    net = pf.netted_costs(st, ["a", "c"])
    c.ok("채권 VM 정반대 두 거래 → 0", pf.total(net) < 1e-6 * pf.total(one), f"{pf.total(net):.3g}")
    names = ["a", "d", "e"]
    cmp_ = pf.compare(st, names)
    c.ok("채권 VM 상계 집합 E/L <= 건별 합", cmp_["netted"]["E/L (고객)"] <= cmp_["naked_sum"]["E/L (고객)"] * (1 + 1e-12),
         f"{cmp_['netted']['E/L (고객)'] / 1e8:.4f}억 vs {cmp_['naked_sum']['E/L (고객)'] / 1e8:.4f}억")
    _, ead_n, _, end_n = pf.netting_ead(st, names)
    ead_k = sum(pf.naked_costs(st, n)["EAD"] for n in names)
    c.ok("채권 VM 기대 EAD 상계 <= 건별 합 (모든 시점)", bool(np.all((ead_n + end_n).mean(axis=0) <= ead_k * (1 + 1e-9) + 1.0)))
    print(f"경로 {P.n_paths}, 시장 {m.as_of}, EE 배열 {np.asarray(net['EE']).shape}")
    c.finish()


if __name__ == "__main__":
    main()
