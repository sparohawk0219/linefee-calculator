"""상계 집합 단위 원가 vs 건별(Naked) 원가 비교 — 실험용 (lab/portfolio, README). 라인피 계산기와 별도다.

고객 한 명(무담보)과의 여러 거래를 같은 시나리오 경로에서 평가해, 상계 효과가 생기는 고객 쪽 항목만 다시 계산한다.
  - E/L (고객): 상계 집합 가치 합의 양(+) 부분 x PD x LGD (pricing.run과 같은 가중치)
  - KVA (고객 신용), KVA (고객 CVA): 상계 집합 SA-CCR EAD (환율 자산군, 통화쌍별 헤징셋, 감독 델타 부호로 상계)
    RC = max(V 합, 0), 승수는 V 합과 AddOn 합으로, EAD = 1.4 x (RC + 승수 x AddOn)
    BA-CVA 유효만기 M = 조정명목 가중 평균 잔존만기 (별표3 126, 거래별 하한 10영업일). M x DF(M)이 M에 대해 오목이라
    만기가 다른 같은 방향 거래를 묶으면 CVA 자본이 건별 합보다 커질 수 있다 (E/L·EAD는 항상 건별 합 이하)
건별과 같다고 보는 항목(상계 효과 없음): FVA (대칭 FTP라 선형), 딜러 쪽 비용(헤지별 단독, VM+IM),
  미수에 묶인 자본, 운영위험. 상품은 통화스왑·FX 선도(SA-CCR 환율 자산군, KRW 다리 하나)만.
고객 CSA: 무담보, 또는 VM만(IM 없음, 임계치 0. 현금 또는 채권). VM 상계 집합은 계산기(pricing.run)와 같은 식을 집합에:
  E/L = E[max(dV 합, 0)] x PD x LGD, dV 합 = 마진 기간(vm_mpor_days) 동안 집합 가치 변화 ~ N(0, s^2)
        (거래별 금리·환율 민감도를 합한 뒤 분산, engine.mpor_sd와 같은 변동성·상관. M40)
  SA-CCR: RC = max(h x max(V 합, 0), 0) (받은 채권만 차감. 낸 채권은 질권이라 RC 없음, 현금 VM은 h = 0 → RC 0), MF = 1.5 sqrt(MPOR / 250), 승수는 h max(V 합, 0)으로
  BA-CVA 유효만기·신용 RW는 무담보와 같다 (계산기: VM이어도 잔존만기)
  채권 VM은 조달이 무담보와 같아 FVA는 여전히 선형(건별 합)
"""
from dataclasses import dataclass, replace

import numpy as np

from linefee.engine import RATE_BUMP, _step_sd, fx_total_variance, gap_exposure, leg_value_paths, mpor_sd, simulate, \
    trade_value_paths
from linefee.market import MarketData
from linefee.pricing import _el_weights, _kva_weights
from linefee.regcap import FX_SF, capital_paths, credit_rw_profile, floor_remaining, fx_adjusted_notional, sa_ccr_ead
from linefee.trade import BankParams, vm_haircut

ITEMS = ("E/L (고객)", "KVA (고객 신용)", "KVA (고객 CVA)")


def fx_delta(trade) -> float:
    """SA-CCR 감독 델타 (환율 자산군): 은행이 외화를 받으면 +1 (환율 상승 시 이익), 주면 -1."""
    foreign = [l for l in trade.legs if l.ccy != "KRW"]
    return foreign[0].sign


def check_deals(deals: list) -> None:
    client = deals[0][1].client
    for name, d in deals:
        tr = d.client_trade
        if tr.product not in ("CCS", "FXFWD") or tr.call is not None or tr.form != "swap":
            raise ValueError(f"{name}: 통화스왑·FX 선도만 지원 (환율 자산군)")
        if sum(l.ccy != "KRW" for l in tr.legs) != 1 or sum(l.ccy == "KRW" for l in tr.legs) != 1:
            raise ValueError(f"{name}: KRW 다리 하나 + 외화 다리 하나인 거래만 지원")
        if d.client.csa.ccp or d.client.csa.im:
            raise ValueError(f"{name}: 무담보 또는 VM만(IM 없음) 고객만 지원")
        if d.client != client:
            raise ValueError(f"{name}: 상계 집합은 고객 한 명")
        if d.mutual_break is not None:
            raise ValueError(f"{name}: Mutual Break 미지원")


@dataclass
class Setting:
    """공유 시나리오와 적분 가중치."""
    m: MarketData
    p: BankParams
    s: object
    times: np.ndarray
    w_el: np.ndarray
    w_kva: np.ndarray
    values: dict          # 거래 이름 -> (경로 x 시점) 고객 거래 가치
    ends: dict            # 거래 이름 -> 마지막 지급 시점
    trades: dict          # 거래 이름 -> 고객 거래
    client: object
    h: float = 0.0        # VM 담보차감률 (채권 VM, 현금 VM 0)
    sdv: dict = None      # VM: 거래 이름 -> (경로 x 시점) 단독 마진 기간 가치 변화 표준편차
    grads: dict = None    # VM: 거래 이름 -> {요인: (경로 x 시점) 민감도}
    sd_f: dict = None     # VM: 요인 -> (시점) 마진 기간 요인 표준편차


DT_PER_SHORTEST = 20     # 가장 짧은 거래 만기를 이 개수 이상의 구간으로 (공유 격자에서 단기 거래 적분 정확도)
DT_FLOOR = 1 / 24        # 격자 간격 하한 (년, 메모리·시간)


def grid_dt(ends: dict, p: BankParams) -> float:
    """공유 격자 간격: min(BankParams.dt, max(최단 만기 / 20, 1/24년)). 단독 계산(pricing.run)은 자기 만기로 격자를 만들지만
    상계 집합은 가장 긴 만기 격자 하나를 써서, 0.25년 간격이면 1년 이하 거래가 노드 몇 개로만 적분된다."""
    return min(p.dt, max(min(ends.values()) / DT_PER_SHORTEST, DT_FLOOR))


def setting(deals: list, m: MarketData, p: BankParams) -> Setting:
    """거래 목록 [(이름, Deal)]의 고객·헤지 통화 전체와 가장 긴 만기로 시나리오를 한 번 만든다 (pricing.run과 같은 식).
    격자 간격은 grid_dt (가장 짧은 거래에 맞춰 줄인다)."""
    check_deals(deals)
    ccys = set().union(*[d.client_trade.currencies | d.hedge_trade.currencies for _, d in deals])
    ends = {n: m.end_time(d.client_trade) for n, d in deals}
    horizon = max(max(ends.values()), max(m.end_time(d.hedge_trade) for _, d in deals))
    p = replace(p, dt=grid_dt(ends, p))
    s = simulate(m, ccys, horizon, p, local=False)
    times = s.times
    disc = m.disc["KRW"].df(times)
    fund_curve = m.local.get("KRW", m.disc["KRW"]) if p.kva_funding == "krw_irs" else m.disc["KRW"]
    r = -np.diff(np.log(fund_curve.df(times))) / np.diff(times) + p.kva_funding_spread
    client = deals[0][1].client
    st = Setting(m, p, s, times, _el_weights(times, disc, client.pd, client.lgd),
                 _kva_weights(times, p.cost_of_capital, r),
                 {n: trade_value_paths(d.client_trade, m, s) for n, d in deals}, ends,
                 {n: d.client_trade for n, d in deals}, client)
    if client.csa.vm:
        st.h = vm_haircut(client.csa, p)
        hold = p.vm_mpor_days / 250
        st.sdv = {n: mpor_sd(d.client_trade, m, s, hold) for n, d in deals}
        st.grads = {n: _grads(d.client_trade, m, s) for n, d in deals}
        st.sd_f = _factor_sd(m, s, hold)
    return st


def _grads(trade, m, s) -> dict:
    """거래 가치의 요인 민감도 (engine.mpor_sd와 같은 식): 금리 요인 중심차분, 환율은 그 통화 다리의 원화 가치."""
    legs_by = {}
    for l in trade.legs:
        legs_by.setdefault(l.ccy, []).append(l)
    g = {}
    for lab in s.labels:
        kind, c = lab.split("_")
        if c not in legs_by:
            continue
        if kind == "r":
            up = replace(s, x={**s.x, c: s.x[c] + RATE_BUMP})
            dn = replace(s, x={**s.x, c: s.x[c] - RATE_BUMP})
            g[lab] = sum(leg_value_paths(l, trade, m, up) - leg_value_paths(l, trade, m, dn)
                         for l in legs_by[c]) / (2 * RATE_BUMP)
        else:
            g[lab] = sum(leg_value_paths(l, trade, m, s) for l in legs_by[c])
    return g


def _factor_sd(m, s, hold) -> dict:
    n = len(s.times)
    out = {}
    for lab in s.labels:
        kind, c = lab.split("_")
        if kind == "r":
            out[lab] = np.full(n, _step_sd(s.sigma[c], s.kappa[c], hold))
        elif c in s.fx and c != "KRW":
            tv = fx_total_variance(m, c, s.times)
            tv_h = np.maximum(np.array([m.term_vol(c, t + hold) ** 2 * (t + hold) for t in s.times]), tv)
            out[lab] = np.sqrt(tv_h - tv)
    return out


def set_mpor_sd(st: Setting, names: list) -> np.ndarray:
    """(경로 x 시점) 상계 집합 가치의 마진 기간 변화 표준편차: 잔존이 남은 거래 민감도를 요인별로 합한 뒤 분산."""
    g = {}
    for n in names:
        live = (st.ends[n] - st.times) > 1e-9
        for k, v in st.grads[n].items():
            g[k] = g.get(k, 0.0) + v * live[None, :]
    keys = [k for k in st.s.labels if k in g]
    var = np.zeros_like(st.values[names[0]])
    for a in keys:
        for b in keys:
            rho = st.s.corr[st.s.labels.index(a), st.s.labels.index(b)]
            var += rho * (st.sd_f[a] * st.sd_f[b])[None, :] * g[a] * g[b]
    return np.sqrt(np.maximum(var, 0.0))


def naked_costs(st: Setting, name: str) -> dict:
    """거래 한 건 단독 (pricing.run의 고객 쪽 계산과 같은 식, 같은 경로)."""
    v, tr, end, cp = st.values[name], st.trades[name], st.ends[name], st.client
    ead = sa_ccr_ead(v, tr, st.times, st.s.fx, cp.csa, np.zeros_like(st.times), end, vm_haircut=st.h)
    cap = capital_paths(ead, cp, st.times, st.p, end)
    if cp.csa.vm:
        exp = gap_exposure(st.sdv[name] * ((end - st.times) > 1e-9)[None, :], 0.0) if cp.pd > 0 and st.p.vm_mpor_days > 0 \
            else np.zeros_like(v)
    else:
        exp = np.maximum(v, 0)
    return {"E/L (고객)": float((exp @ st.w_el).mean()),
            "KVA (고객 신용)": float((cap["ccr"] @ st.w_kva).mean()),
            "KVA (고객 CVA)": float((cap["cva"] @ st.w_kva).mean()),
            "EE": exp.mean(axis=0), "EAD": ead.mean(axis=0)}


def netting_ead(st: Setting, names: list) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(V 합, EAD, 유효만기 M, 만기 노드 EAD) 각 (경로 x 시점). 무담보 상계 집합 SA-CCR (환율 자산군).

    거래의 마지막 지급 노드(잔존 0)에서는 단독 계산과 같은 규칙: 그 거래의 결제 직전 가치는 RC = max(V, 0)만 남고 M = 0
    (CVA 0). 상계 집합의 RC·승수·유효만기는 잔존이 남은 거래로만 계산하고, 만기 노드 거래는 따로 둔다 (end_ead).
    E/L은 결제 직전 가치까지 상계 집합 합으로 본다 (V 합에 포함).
    """
    times, fx = st.times, st.s.fx
    v = sum(st.values[n] for n in names)
    v_live = np.zeros_like(v)         # 잔존이 남은 거래의 가치 합
    end_ead = np.zeros_like(v)        # 마지막 지급 노드 거래의 단독 RC (x 1.4)
    hedging = {}                      # 통화쌍(외화) -> 유효명목 합 (경로 x 시점, 부호 포함)
    notional = np.zeros_like(v)       # 조정명목 합 (유효만기 가중치)
    weighted_m = np.zeros_like(v)
    for n in names:
        tr, end = st.trades[n], st.ends[n]
        raw = end - times
        live = raw > 1e-9
        at_end = np.abs(raw) <= 1e-9
        remaining = floor_remaining(np.maximum(raw, 0.0))
        mf = np.where(live, 1.5 * np.sqrt(st.client.csa.reg_mpor_days / 250), 0.0) if st.client.csa.vm \
            else np.sqrt(np.minimum(remaining, 1.0))
        d = fx_adjusted_notional(tr, fx) * live[None, :]
        ccy = next(l.ccy for l in tr.legs if l.ccy != "KRW")
        hedging[ccy] = hedging.get(ccy, 0.0) + fx_delta(tr) * d * mf[None, :]
        notional += d
        weighted_m += d * remaining[None, :]
        v_live += st.values[n] * live[None, :]
        end_rc = st.h * np.maximum(st.values[n], 0.0) if st.client.csa.vm else np.maximum(st.values[n], 0.0)
        end_ead += 1.4 * end_rc * at_end[None, :]
    addon = sum(FX_SF * np.abs(en) for en in hedging.values())
    excess = st.h * np.maximum(v_live, 0.0) if st.client.csa.vm else v_live     # VM: V - C = h max(V, 0) (낸 채권은 질권, 현금 VM h = 0)
    rc = np.maximum(excess, 0.0)
    mult = np.minimum(1.0, 0.05 + 0.95 * np.exp(np.minimum(excess / np.maximum(1.9 * addon, 1e-9), 0.0)))
    ead = np.where(notional > 0, 1.4 * (rc + mult * addon), 0.0)
    m_eff = np.where(notional > 0, weighted_m / np.maximum(notional, 1e-300), 0.0)
    return v, ead, m_eff, end_ead


def netted_costs(st: Setting, names: list) -> dict:
    """상계 집합 단위 고객 쪽 원가 (원)."""
    p, cp = st.p, st.client
    v, ead, m_eff, end_ead = netting_ead(st, names)
    if cp.csa.vm:
        exp = gap_exposure(set_mpor_sd(st, names), 0.0) if cp.pd > 0 and p.vm_mpor_days > 0 else np.zeros_like(v)
    else:
        exp = np.maximum(v, 0)
    dfm = np.where(m_eff > 0, (1 - np.exp(-0.05 * m_eff)) / np.maximum(0.05 * m_eff, 1e-12), 0.0)
    k_cva = p.ba_cva_ds * cp.cva_rw / p.ba_cva_alpha * m_eff * dfm * ead * p.ba_cva_marginal_factor
    rw = credit_rw_profile(cp, m_eff)
    ccr = (ead * rw + end_ead * credit_rw_profile(cp, np.zeros_like(m_eff))) * p.capital_ratio
    cva = k_cva * 12.5 * p.capital_ratio
    return {"E/L (고객)": float((exp @ st.w_el).mean()),
            "KVA (고객 신용)": float((ccr @ st.w_kva).mean()),
            "KVA (고객 CVA)": float((cva @ st.w_kva).mean()),
            "EE": exp.mean(axis=0), "EAD": (ead + end_ead).mean(axis=0)}


def total(c: dict) -> float:
    return sum(c[k] for k in ITEMS)


def compare(st: Setting, names: list) -> dict:
    """건별 합 vs 상계 집합. 값은 원."""
    naked = {n: naked_costs(st, n) for n in names}
    net = netted_costs(st, names)
    out = {"naked": {n: {k: c[k] for k in ITEMS} for n, c in naked.items()},
           "naked_sum": {k: sum(c[k] for c in naked.values()) for k in ITEMS},
           "netted": {k: net[k] for k in ITEMS}}
    out["naked_sum"]["합계"] = total(out["naked_sum"])
    out["netted"]["합계"] = total(out["netted"])
    return out


def incremental(st: Setting, book: list, new: str) -> dict:
    """신규 거래 new의 증분 원가 = 상계 집합(book + new) - 상계 집합(book), 건별 단독 원가와 함께. 값은 원."""
    before = netted_costs(st, book) if book else {k: 0.0 for k in ITEMS}
    after = netted_costs(st, book + [new])
    alone = naked_costs(st, new)
    inc = {k: after[k] - before[k] for k in ITEMS}
    inc["합계"] = total(inc)
    return {"incremental": inc, "naked": {**{k: alone[k] for k in ITEMS}, "합계": total(alone)}}
