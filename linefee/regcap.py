"""규제자본(SA-CCR, 신용 RWA, BA-CVA)과 증거금(SIMM) — 거래 1건, 상계 집합 단독.

근거: 은행업감독업무시행세칙 별표3 (SA-CCR 266~267, CVA 306·313), ISDA SIMM.
"""
from statistics import NormalDist

import numpy as np

from simm import PARAMS, VERTICES, vertex_pv01

from .market import MarketData
from .trade import CSA, BankParams, Counterparty, Trade, fixed_amounts

FX_SF = 0.04   # SA-CCR 환율 감독요인
IR_SF = 0.005  # SA-CCR 금리 감독요인
MIN_HOLD = 10 / 250   # 10영업일 (년). 코드의 MPOR 환산(영업일 / 250)과 같은 관행


def floor_remaining(remaining: np.ndarray) -> np.ndarray:
    """잔존만기에 10영업일 하한. 만기 시점 노드(잔존 0)는 그대로 0으로 둔다 (add-on 0, RC만 남김)."""
    return np.where(remaining > 1e-9, np.maximum(remaining, MIN_HOLD), 0.0)


# ---------------------------------------------------------------------------
# SA-CCR
# ---------------------------------------------------------------------------
def fx_adjusted_notional(trade: Trade, fx_paths: dict) -> np.ndarray:
    """(경로 x 시점) 환율 자산군 조정명목, 원화.

    KRW 다리가 있으면 외화 다리 명목을 그 시점 환율로 환산. 두 다리 모두 외화면 큰 쪽 (CRE52.43).
    통화스왑은 환율 자산군 하나로만 분류한다 (금리 다리 제외, 확정 사항).
    """
    foreign = [l for l in trade.legs if l.ccy != "KRW"]
    if not foreign:
        return np.zeros_like(fx_paths["KRW"])
    return np.max([l.notional * fx_paths[l.ccy] for l in foreign], axis=0)


def addon_before_mf(trade: Trade, times: np.ndarray, fx_paths: dict, end: float,
                    notional_factor: np.ndarray | None = None) -> np.ndarray:
    """(경로 x 시점) 만기계수 적용 전 add-on, 원화.

    통화스왑·FX 선도: 환율 자산군, 4% x 조정명목
    IRS·OIS: 금리 자산군, 0.5% x 명목(원화) x 감독 듀레이션 SD = (1 - e^{-0.05 E}) / 0.05,
             E = 잔존만기 (하한 10영업일, 267.자.(1). 만기 시점 노드는 0), 감독 델타 |1|. 거래 1건이라 헤징셋·만기 버킷 간 상계 없음
    end: 마지막 지급 시점 (MarketData.end_time)
    notional_factor: 시점별 명목 배수 (제로 다리: 잔존 기간 평균 누적 원금 / 원금, engine.accreted_factor). 없으면 1
    """
    if trade.product == "IRS":
        leg = trade.legs[0]
        remaining = np.maximum(end - times, 0.0)
        sd = (1 - np.exp(-0.05 * floor_remaining(remaining))) / 0.05
        nf = np.ones_like(times) if notional_factor is None else notional_factor
        return IR_SF * leg.notional * fx_paths[leg.ccy] * (sd * nf)[None, :]
    return FX_SF * fx_adjusted_notional(trade, fx_paths)


def sa_ccr_ead(value: np.ndarray, trade: Trade, times: np.ndarray, fx_paths: dict,
               csa: CSA, im_received: np.ndarray, end: float, notional_factor: np.ndarray | None = None,
               vm_haircut: float = 0.0) -> np.ndarray:
    """(경로 x 시점) EAD (원화). 경로별 RC·승수로 계산한다 (기대 EAD는 경로 평균).

    im_received: 받은 IM, (시점) 또는 (경로 x 시점) (콜러블 경로별 IM, M36). NICA = 받은 IM x (1 - IM 차감률)도 같은 모양이다.

    마지막 지급 시점 t = end에서는 결제 직전 가치를 쓴다: 무담보는 RC만 남고(MF = 0) CVA는 M = 0으로 0.
    현금 VM 상계 집합은 RC = 0이고 add-on도 0으로 둔다(EAD 0).
    무담보: RC = max(V, 0), MF = sqrt(min(잔존만기, 1년)), 잔존만기 하한 10영업일 (267.카.(1)). 만기 시점 노드는 MF = 0
    담보(VM, 임계치 0, 정산 지연 0): C = V → RC = max(-NICA, TH + MTA - NICA, 0) = 0,
          MF = 1.5 x sqrt(MPOR / 250)
    채권 VM (vm_haircut = h > 0, M37. 기본 h = 0이면 현금 VM과 같다): 받은 채권만 (1 - h)로 평가한다. 낸 채권은 질권설정(소유권 유지)이라
          상대 부도로 잃지 않으므로 늘려 보지 않는다(266.다(2): 은행이 낸 비분리담보만 차감) → V - C = h x max(V, 0).
          x = h x max(V, 0) - NICA,  RC = max(x, 0),  초과담보 = x. 마지막 지급 노드에도 RC가 남는다 (add-on은 0)
    승수 = min(1, 0.05 + 0.95 x exp((V - C - NICA) / (2 x 0.95 x AddOn)))
    EAD = 1.4 x (RC + 승수 x AddOn)
    """
    remaining = np.maximum(end - times, 0.0)
    alive = times <= end + 1e-9    # 마지막 지급 시점까지 (그 시점 가치 = 결제 직전, MF·잔존만기 0)
    base = addon_before_mf(trade, times, fx_paths, end, notional_factor)
    if csa.vm:
        # 마지막 지급 시점에는 남은 위험이 없다(담보 = 결제 직전 가치, MPOR 동안 남는 거래 없음) → add-on 0
        mf = np.where(remaining > 1e-9, 1.5 * np.sqrt(csa.reg_mpor_days / 250), 0.0)
        nica = im_received * (1 - csa.im_haircut) if csa.im else np.zeros_like(times)
        nica = nica if nica.ndim == 2 else nica[None, :]     # (경로 x 시점) 경로별 IM (M36 콜러블) 또는 (1 x 시점)
        addon = base * mf[None, :]
        if vm_haircut > 0:   # 채권 VM (M37): 담보차감률만큼 담보가 모자란다
            excess = vm_haircut * np.maximum(value, 0.0) - nica   # 낸 채권은 질권(소유권 유지)이라 초과담보 없음
            rc = np.maximum(excess, 0.0)
        else:
            excess = -np.broadcast_to(nica, addon.shape)
            rc = np.zeros_like(addon)
    else:
        mf = np.sqrt(np.minimum(floor_remaining(remaining), 1.0))
        addon = base * mf[None, :]
        excess = value
        rc = np.maximum(value, 0.0)
    mult = np.minimum(1.0, 0.05 + 0.95 * np.exp(np.minimum(excess / np.maximum(1.9 * addon, 1e-9), 0.0)))
    ead = 1.4 * (rc + mult * addon)
    return np.where(alive[None, :], ead, 0.0)


def capital_paths(ead: np.ndarray, cp: Counterparty, times: np.ndarray, p: BankParams,
                  end: float) -> dict:
    """필요자본 (원화, CET1 목표비율 기준). ead는 (시점) 또는 (경로 x 시점).

    신용: EAD x RW x 목표비율
    BA-CVA(축약형, 헤지 없음): K = DS x RW_cva / alpha x M x DF(M) x EAD, M = max(잔존만기, 10영업일)(상한 없음)
          은행 CVA 포트폴리오 대비 증분 = K x 한계계수. 필요자본 = K x 12.5 x 목표비율
    """
    # M 하한 10영업일: 126.다(상계계약 하 장외파생상품의 하한은 최소보유기간 10영업일), 5년 상한 해제는 313.(3).
    # 126.가의 1년 하한은 쓰지 않는다 (상계계약 하 장외파생이라 126.다가 적용). 만기 시점 노드(잔존 0)는 M = 0 (RC만 남김).
    m = floor_remaining(np.maximum(end - times, 0.0))
    dfm = np.where(m > 0, (1 - np.exp(-0.05 * m)) / np.maximum(0.05 * m, 1e-12), 0.0)
    k_cva = p.ba_cva_ds * cp.cva_rw / p.ba_cva_alpha * m * dfm * ead * p.ba_cva_marginal_factor
    rw = credit_rw_profile(cp, m)
    return {
        "ead": ead,
        "ccr": ead * rw * p.capital_ratio,
        "cva": k_cva * 12.5 * p.capital_ratio,
        "rwa_ccr": ead * rw,
        "rwa_cva": k_cva * 12.5,
    }


# ---------------------------------------------------------------------------
# 기본내부등급법 (기업 익스포저, 별표3 120·123·124·126)
# ---------------------------------------------------------------------------
IRB_PD_FLOOR = 0.0005     # 123: 기업 PD 하한 0.05%
_N = NormalDist()


def irb_rw(pd: float, lgd: float, m, sales_eok: float | None = None):
    """기업 익스포저 RW (소수, 12.5 x K). m은 유효만기(년, 스칼라 또는 배열), 1.06 승수 없음(2020 폐지).

    R = 0.12 w + 0.24 (1 - w), w = (1 - e^(-50 PD)) / (1 - e^(-50))
    중소기업(매출 700억 이하): R - 0.04 x (1 - (S - 7) / 63), S = 매출(10억원 단위, 70억 미만은 7)
    K = [LGD N((G(PD) + sqrt(R) G(0.999)) / sqrt(1 - R)) - PD LGD] x (1 + (M - 2.5) b) / (1 - 1.5 b),
    b = (0.11852 - 0.05478 ln PD)^2. PD 100%(부도)는 K = 0 (기본내부등급법은 EL_best = LGD로 봄).
    """
    if pd >= 1.0:
        return np.zeros_like(np.asarray(m, dtype=float))
    pd = max(pd, IRB_PD_FLOOR)
    w = (1 - np.exp(-50 * pd)) / (1 - np.exp(-50))
    r = 0.12 * w + 0.24 * (1 - w)
    if sales_eok is not None and sales_eok <= 700:
        s = max(sales_eok, 70) / 10
        r -= 0.04 * (1 - (s - 7) / 63)
    b = (0.11852 - 0.05478 * np.log(pd)) ** 2
    cond = _N.cdf((_N.inv_cdf(pd) + np.sqrt(r) * _N.inv_cdf(0.999)) / np.sqrt(1 - r))
    k0 = lgd * cond - pd * lgd
    return 12.5 * k0 * (1 + (np.asarray(m, dtype=float) - 2.5) * b) / (1 - 1.5 * b)


def credit_rw_profile(cp: Counterparty, m: np.ndarray):
    """시점별 신용 RW. 고정 RW면 스칼라, 기본내부등급법이면 유효만기 M(t)에 따른 배열.

    유효만기: 126.다(상계계약 하 장외파생) 하한 10영업일(잔존 0 노드는 RC만 남으므로 아무 값이나 무방), 126.가 상한 5년.
    """
    if not cp.irb:
        return cp.credit_rw
    return irb_rw(cp.pd, cp.irb_lgd, np.clip(np.maximum(m, MIN_HOLD), MIN_HOLD, 5.0), cp.sales_eok)


# ---------------------------------------------------------------------------
# SIMM (RatesFX delta, 계산통화 USD, 단독, 임계치 없음)
# ---------------------------------------------------------------------------
LOW_VOL = {"JPY"}
# SIMM 33.(1) 일반 변동성 통화 (v2.8). LOW_VOL도 아니고 여기도 없으면 고변동성 (BRL 등, rw_high). FX는 BRL도 일반 그룹 (67~68)
REGULAR_VOL = {"USD", "EUR", "GBP", "CHF", "AUD", "NZD", "CAD", "SEK", "NOK", "DKK", "HKD", "KRW", "SGD", "TWD"}


def ir_risk_weights(ccy: str, prm: dict, version: str) -> np.ndarray:
    if ccy in LOW_VOL:
        return np.array(prm["rw_low"])
    if ccy in REGULAR_VOL:
        return np.array(prm["rw_regular"])
    if prm.get("rw_high") is None:
        raise ValueError(f"SIMM {version}의 고변동성 통화 금리 위험가중치가 없다 ({ccy}). 2.8+2512로 계산한다")
    return np.array(prm["rw_high"])


def _flows_for_simm(leg, trade: Trade, t: float, m: MarketData) -> tuple[np.ndarray, np.ndarray]:
    """t 이후 (남은 기간, 금액). 인도 거래는 원금 교환 제외 (실물 인수도 통화스왑 원금·FX 선도는 IM 대상 아님).
    ND 거래는 원금(만기 원금 교환이 있을 때)을 넣는다: IM 면제는 실물 인수도만이고 차액결제는 대상이다 (BCBS-IOSCO, M42).

    변동 다리는 다음 지급일에 (명목 + 확정 쿠폰), 만기에 -명목(ND 원금이면 0), 스프레드는 각 지급일로 바꿔 놓는다.
    """
    sc = m.schedule(trade, leg)
    pay, start, accr_all = sc.pay, sc.start, sc.accr
    live = pay > t + 1e-9
    if not live.any():
        return np.array([]), np.array([])
    p_i, s_i, accr = pay[live], start[live], accr_all[live]
    tau = p_i - t
    principal = trade.nd and leg.final_exchange
    if leg.kind != "float":
        amt = fixed_amounts(leg, accr_all)[live].astype(float)
        if principal:
            amt[-1] += leg.notional
        return tau, amt
    proj = m.proj[leg.ccy]
    amt = leg.notional * leg.rate * accr
    first_fix = proj.df(s_i[0]) / proj.df(p_i[0]) - 1 if s_i[0] <= t + 1e-9 else 0.0
    amt = amt.astype(float)
    if s_i[0] <= t + 1e-9:          # 다음 지급일에 명목 + 확정 쿠폰
        amt[0] += leg.notional * (1 + first_fix)
    else:                           # 아직 시작 전: 시작일에 명목
        tau = np.concatenate([[s_i[0] - t], tau])
        amt = np.concatenate([[leg.notional], amt])
    if not principal:
        amt[-1] -= leg.notional
    return tau, amt


def vega_by_vertex(expiries: np.ndarray, vr: np.ndarray) -> np.ndarray:
    """만기별 vega 위험 노출을 SIMM vertex(VERTICES)에 선형으로 나눈다 (delta의 vertex_pv01과 같은 방식)."""
    out = np.zeros(len(VERTICES))
    for x, d in zip(expiries, vr):
        j = int(np.searchsorted(VERTICES, x))
        if j == 0:
            out[0] += d
        elif j >= len(VERTICES):
            out[-1] += d
        else:
            w = (VERTICES[j] - x) / (VERTICES[j] - VERTICES[j - 1])
            out[j - 1] += w * d
            out[j] += (1 - w) * d
    return out


def simm_vega_margin(vr_vertex: np.ndarray, version: str) -> float | None:
    """통화 하나의 IR vega 마진 (SIMM 10(d)~(f)): VR_k = VRW x vega 노출, K = sqrt(VR rho VR). 집중도 계수 1
    (임계값 USD 3,800mm, 거래 1건은 훨씬 작다). 위험가중치가 PARAMS에 없으면 None (미반영)."""
    prm = PARAMS[version]
    if prm.get("rw_vega") is None:
        return None
    ws = prm["rw_vega"] * vr_vertex
    return float(np.sqrt(max(ws @ prm["tenor_corr"] @ ws, 0.0)))


Z995 = 2.5758293035489004   # Phi^-1(99.5%)


def curvature_sf(expiry_years: np.ndarray) -> np.ndarray:
    """SIMM 곡률 척도 함수 SF(D) = 0.5 min(1, 14 / D), D = 만기 일수 (1년 = 365일)."""
    d = np.maximum(np.asarray(expiry_years, dtype=float) * 365.0, 1e-9)
    return 0.5 * np.minimum(1.0, 14.0 / d)


def simm_curvature_margin(cvr_vertex: np.ndarray, version: str) -> float | None:
    """통화 하나의 IR 곡률 마진 (SIMM 11(c)~(d)): K = sqrt(CVR rho^2 CVR), theta = min(sum CVR / sum |CVR|, 0),
    lambda = (Phi^-1(99.5%)^2 - 1)(1 + theta) - theta, 마진 = max(sum CVR + lambda K, 0) x HVR_IR^-2."""
    prm = PARAMS[version]
    if prm.get("hvr_ir") is None:
        return None
    tot = float(cvr_vertex.sum())
    absum = float(np.abs(cvr_vertex).sum())
    if absum == 0:
        return 0.0
    k = float(np.sqrt(max(cvr_vertex @ (prm["tenor_corr"] ** 2) @ cvr_vertex, 0.0)))
    theta = min(tot / absum, 0.0)
    lam = (Z995**2 - 1) * (1 + theta) - theta
    return max(tot + lam * k, 0.0) / prm["hvr_ir"] ** 2


def simm_im(trade: Trade, t: float, m: MarketData, version: str, vega_vr: np.ndarray | None = None,
            curv_cvr: np.ndarray | None = None, opt_delta: np.ndarray | None = None,
            fx_value: float | None = None) -> float:
    """t 시점 SIMM IM (원화). 오늘 커브의 선도와 선도환율로 남은 현금흐름을 평가한다.
    vega_vr, curv_cvr: 콜러블 거래의 IR vega·곡률 위험 노출 (vertex별, 원화). IR 위험군 마진 = delta + vega + 곡률 (5절).
    opt_delta: 콜러블 옵션 delta (vertex별, 원화, 거래 통화). 기초 현금흐름 delta에 더한다 (M35: 민감도는 옵션 포함 가치).
    fx_value: 콜러블 가치 V(t) (원화). 주면 FX 민감도를 기초 현금흐름 PV 대신 이 값의 1%로 잡는다 (M35, 엔진 가치 기준).
    콜러블은 단일 통화 거래다."""
    if trade.product == "FXFWD" and not trade.nd:   # 실물 인수도 선도는 IM 대상 아님, NDF는 대상 (M42)
        return 0.0
    prm = PARAMS[version]
    k_b, s_b, fx_pv = {}, {}, {}
    for leg in trade.legs:
        tau, amt = _flows_for_simm(leg, trade, t, m)
        if len(tau) == 0:
            continue
        fx = float(m.fwd_fx(leg.ccy, t))
        disc = m.disc_for(leg)
        sens = leg.sign * fx * vertex_pv01(disc, t, tau, amt)
        k_b[leg.ccy] = k_b.get(leg.ccy, 0) + sens
        pv = leg.sign * fx * float(np.sum(amt * disc.df(t + tau) / disc.df(t)))
        fx_pv[leg.ccy] = fx_pv.get(leg.ccy, 0) + pv
    if not k_b:
        return 0.0
    if opt_delta is not None:
        k_b[trade.legs[0].ccy] = k_b.get(trade.legs[0].ccy, 0) + opt_delta
    if fx_value is not None:
        fx_pv = {trade.legs[0].ccy: fx_value}
    kk, ss = [], []
    for ccy, s in k_b.items():
        rw = ir_risk_weights(ccy, prm, version)
        ws = rw * s
        k2 = ws @ prm["tenor_corr"] @ ws
        ws_sum = ws.sum()
        if ccy != "USD":   # 통화간 베이시스 (USD 대비)
            wb = prm["rw_basis"] * s.sum()
            k2 += wb**2 + 2 * prm["rho_basis"] * wb * ws_sum
            ws_sum += wb
        k = np.sqrt(max(k2, 0.0))
        kk.append(k)
        ss.append(np.clip(ws_sum, -k, k))
    kk, ss = np.array(kk), np.array(ss)
    ir2 = (kk**2).sum() + prm["gamma"] * (ss.sum() ** 2 - (ss**2).sum())
    ir = np.sqrt(max(ir2, 0.0))
    if vega_vr is not None:
        ir += simm_vega_margin(vega_vr, version) or 0.0
    if curv_cvr is not None:
        ir += simm_curvature_margin(curv_cvr, version) or 0.0
    ws_fx = np.array([prm["rw_fx"] * 0.01 * v for c, v in fx_pv.items() if c != "USD"])
    fx2 = (ws_fx**2).sum() + prm["rho_fx"] * (ws_fx.sum() ** 2 - (ws_fx**2).sum())
    fxm = np.sqrt(max(fx2, 0.0))
    return float(np.sqrt(ir**2 + fxm**2 + 2 * prm["psi_ir_fx"] * ir * fxm))


def im_profile(trade: Trade, times: np.ndarray, m: MarketData, version: str, sens=None) -> np.ndarray:
    """시점별 IM. 시뮬레이션 노드마다 직접 계산한다 (마지막 지급 시점부터 0).

    예전에는 연 단위 격자에서 구해 선형 보간했는데, 연 지급 거래는 지급일이 격자 바로 뒤라 격자 값이 모두 지급 직전
    (남은 쿠폰 포함) IM이 되어 IM이 체계적으로 과대했다(지급 직후 계단 하락을 놓침, Run C L-038). 노드에서 직접 계산하면 보간 편향이 없다.

    sens: 콜러블 거래의 옵션 포함 민감도 (callable.simm_sens, M35). 마지막 콜일 전 노드는 기초 현금흐름 delta에 옵션 delta를 더하고,
    FX 민감도를 콜러블 가치 V(t)로 잡고, vega·곡률(sens.vega가 있을 때)을 더한다. 마지막 콜일 뒤 노드는 기초 스왑 그대로다.
    """
    end = m.end_time(trade)
    if sens is None:
        return np.array([simm_im(trade, float(t), m, version) if t < end - 1e-9 else 0.0 for t in times])
    calls = sens.calls
    out = []
    for i, t in enumerate(times):
        if t >= end - 1e-9:
            out.append(0.0)
            continue
        live = calls > t + 1e-9
        if not live.any():
            out.append(simm_im(trade, float(t), m, version))
            continue
        out.append(_callable_node_im(trade, float(t), m, version, calls[live], sens.delta[i], sens.value[i],
                                     None if sens.vega is None else sens.vega[i, live]))
    return np.array(out)


def _callable_node_im(trade: Trade, t: float, m: MarketData, version: str, calls: np.ndarray, delta: np.ndarray,
                      value: float, vega: np.ndarray | None) -> float:
    """콜러블 거래 한 상태의 노드 IM (원화). calls: t 뒤 콜일, delta: 옵션 delta (vertex), value: FX용 가치, vega: 그 콜일들의 vega
    (모두 통화 단위, 은행 기준). 콜일 - t를 vega 만기로 쓴다.
    이 IM은 SA-CCR에서 받은 IM(상대방이 낸 IM)으로 쓰므로 곡률은 상대방 쪽 부호(-vega)로 계산한다 (vega 마진은 부호 무관)."""
    fx = float(m.fwd_fx(trade.legs[0].ccy, t))
    vv = cv = None
    if vega is not None:
        e = calls - t
        v = vega * fx
        vv, cv = vega_by_vertex(e, v), vega_by_vertex(e, -curvature_sf(e) * v)
    return simm_im(trade, t, m, version, vv, cv, delta * fx, float(value) * fx)


def im_ladder(trade: Trade, times: np.ndarray, m: MarketData, version: str, sens) -> np.ndarray:
    """(시점 x 사다리 점) 콜러블 IM (원화, M36). 0 < t < 마지막 콜일 노드에서 점 x_{t,k}마다 im_profile의 노드 식
    (기초 delta + 점의 옵션 delta, 점의 FX용 가치, 점의 vega·곡률)을 쓴다. t = 0 노드는 한 상태라 모든 점이 가운데 점 값이다.
    그 밖의 노드(마지막 콜일 뒤, 만기 뒤)는 0으로 둔다 (path_im은 그 노드에서 사다리를 쓰지 않는다)."""
    calls = sens.calls
    end = m.end_time(trade)
    n_l = sens.ladder.shape[1]
    out = np.zeros((len(times), n_l))
    for i, t in enumerate(times):
        live = calls > t + 1e-9
        if t >= end - 1e-9 or not live.any():
            continue
        ks = range(n_l) if t > 0 else [n_l // 2]
        for k in ks:
            out[i, k] = _callable_node_im(trade, float(t), m, version, calls[live], sens.ladder_delta[i, k],
                                          sens.ladder_value[i, k],
                                          None if sens.ladder_vega is None else sens.ladder_vega[i, k, live])
        if t <= 0:
            out[i] = out[i, n_l // 2]
    return out


def path_im(trade: Trade, times: np.ndarray, m: MarketData, version: str, sens, xhat: np.ndarray,
            alive: np.ndarray) -> np.ndarray:
    """(경로 x 시점) 콜러블 IM (원화, M36). 양방향 SIMM이라 받은 IM·낸 IM이 같은 행렬이다.

    0 < t < 마지막 콜일: alive(p, t) x [사다리 IM(t, .)를 경로 상태 x^(p, t)로 선형 보간, 사다리 밖은 끝값]
    t = 0: 모든 경로가 한 상태 x* = 0의 IM. 마지막 콜일 <= t < 만기: alive x 기초 스왑 IM (민감도 인자 없는 im_profile 식). 만기 뒤 0.
    xhat·alive: callable.deal_paths의 경로 상태·콜 전 여부 (EAD와 같은 alive, 콜일 노드는 행사 판단 전이라 1).
    """
    calls = sens.calls
    end = m.end_time(trade)
    lad = im_ladder(trade, times, m, version, sens)
    out = np.zeros(np.shape(alive))
    for i, t in enumerate(times):
        if t >= end - 1e-9:
            continue
        if not (calls > t + 1e-9).any():
            out[:, i] = alive[:, i] * simm_im(trade, float(t), m, version)
        elif t <= 0:
            out[:, i] = lad[i, sens.ladder.shape[1] // 2]
        else:
            out[:, i] = alive[:, i] * np.interp(xhat[:, i], sens.ladder[i], lad[i])
    return out


def path_mean(im: np.ndarray) -> np.ndarray:
    """(경로 x 시점) IM의 시점별 경로 평균. 모든 경로가 같은 값인 시점(t = 0 등)은 그 값 그대로다 (부동소수 평균의 끝자리 오차 없이)."""
    same = np.all(im == im[:1], axis=0)
    return np.where(same, im[0], im.mean(axis=0))


# ---------------------------------------------------------------------------
# CCP IM (은행 일방 납부): 보유기간 VaR 근사
# ---------------------------------------------------------------------------
def ccp_im_profile(trade: Trade, times: np.ndarray, m: MarketData, sigma: float,
                   mpor_days: int = 5, conf: float = 0.99) -> np.ndarray:
    """시점별 CCP IM (원화) = z(conf) x sigma x sqrt(mpor / 250) x |PV01 (금리 1 = 100% 기준)|.

    sigma: 해당 통화 금리 평행이동 연 변동성 (정규, 과거 추정).
    PV01: 두 다리의 순 PV01. 현금흐름은 원금 제외, 오늘 커브의 선도로 평가하고(변동 다리는 다음 리셋일에
          명목 + 확정 쿠폰, 만기에 -명목으로 바꿔 놓음) 해당 다리 할인 커브 평행이동으로 계산한다.
    실제 CCP 모형(과거 시나리오 VaR 등)의 근사이며 시뮬레이션 노드마다 직접 계산한다 (보간 편향 없음, im_profile과 같은 이유).
    """
    z = NormalDist().inv_cdf(conf)
    end = m.end_time(trade)
    vals = []
    for t in times:
        if t >= end - 1e-9:
            vals.append(0.0)
            continue
        dv = 0.0
        for leg in trade.legs:
            tau, amt = _flows_for_simm(leg, trade, t, m)
            if len(tau) == 0:
                continue
            disc = m.disc_for(leg)
            pv = amt * disc.df(t + tau) / disc.df(t)
            dv += leg.sign * float(m.fwd_fx(leg.ccy, t)) * float(np.sum(tau * pv))
        vals.append(z * sigma * np.sqrt(mpor_days / 250) * abs(dv))
    return np.array(vals)
