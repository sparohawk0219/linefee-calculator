"""위험요인 시뮬레이션과 경로별 거래 가치.

위험요인 (KRW 기준, 거래에 필요한 통화만)
    금리: 통화별 평행이동 요인 x_c(t). 정규, 평균회귀 kappa (0이면 Ho-Lee)
          P_c(t,T) = P_c(0,T)/P_c(0,t) x exp(-B(T-t) x_c(t) - B(T-t)^2 Var[x_c(t)] / 2)
          B(tau) = (1 - e^{-kappa tau}) / kappa  (kappa = 0이면 tau)
          → 경로 평균 할인계수 = 오늘의 선도 할인계수
    환율: X_c(t) = F_c(t) x exp(W_c(t) - V_c(t)/2), F_c = 선도, V_c(t) = max_{s<=t} (만기 s 내재변동성)^2 x s
          (총분산이 줄어드는 구간은 증분 0. 증분과 드리프트가 같은 V를 써 E[X] = F)
상관: 과거 5년 주간 추정. 단 USDKRW-JPYKRW·USDKRW-BRLKRW 상관은 USDJPY·USDBRL 내재변동성에서 역산한 값.
ND 거래(M42): USD가 아닌 다리 현금흐름 x 고정일 환율을 결제일에 USD로 준다. 가치는 인도 거래의 현금흐름에
      [D_USD(결제)/D_USD(고정)] / [D_c(결제)/D_c(고정)]를 곱한 것 (고정일~결제일 2영업일 할인 차이, 오늘 커브로 고정).
      바꾼 행렬이 양정치가 아니면 고유값을 잘라 가장 가까운 상관행렬로 고친다.
외화 금리 요인에는 quanto 드리프트를 넣는다: x_c(t)에서 Cov(W_c(t), x_c(t))를 뺀다(이산 격자에서 정확히).
      그래야 원화로 본 외화 현금흐름의 경로 평균 E[X_c(t) P_c(t,T)]이 오늘 커브의 선도가치와 같다.
할인 커브와 추정 커브는 같은 요인으로 움직인다(베이시스 고정).
현금흐름: 실제 지급일·일수 계산(curves.schedule). 시점 t의 가치는 t 당일 지급분을 포함한다(지급 직전 가치).
"""
import math
from dataclasses import dataclass, replace

import numpy as np

from . import curves as cv
from .market import MarketData
from .trade import ND_SETTLE, BankParams, Leg, Trade, fixed_amounts, period_growth, price_leg, rate_derivative

CCY_ORDER = ("USD", "KRW", "JPY", "BRL")   # 요인 순서 (기존 통화 순서를 유지하고 새 통화는 뒤에 붙인다)


@dataclass
class Scenario:
    times: np.ndarray                 # 0 ~ 만기, 간격 dt
    x: dict                           # 통화 -> (경로 x 시점) 금리 요인
    var: dict                         # 통화 -> (시점) Var[x]
    fx: dict                          # 통화 -> (경로 x 시점) 1단위당 원화. KRW = 1
    kappa: dict                       # 통화 -> 금리 평균회귀 kappa (rate_kappas)
    corr: np.ndarray
    labels: list
    sigma: dict = None                # 통화 -> 금리 요인 연 변동성 (kappa != 0이면 10년 변동성 유지로 다시 맞춘 값)
    rate_vol: dict = None             # 통화 -> 10년 금리 연 변동성 (과거 추정 x 배수. 평행이동 근사 CCP IM에 쓴다)


def _nearest_corr(c: np.ndarray) -> np.ndarray:
    w, v = np.linalg.eigh((c + c.T) / 2)
    if w.min() > 1e-8:
        return c
    c2 = v @ np.diag(np.maximum(w, 1e-6)) @ v.T
    d = np.sqrt(np.diag(c2))
    return c2 / np.outer(d, d)


REF_TENOR = 10.0     # 과거 변동성 추정 만기 (년). kappa가 있으면 이 만기 제로금리 변동성을 유지하도록 sigma를 맞춘다 (M26)


KAPPA_FLOOR = 0.01   # 과거 추정 kappa의 하한 (연 1%, M34). 엔·원은 단기 금리가 묶여 추정치가 음수(발산)로 나온다


def rate_kappas(m: MarketData, ccys, p: BankParams, local: bool = False) -> dict:
    """통화별 금리 평균회귀 kappa. 관리자 입력(p.rate_mean_reversion)이 있으면 모든 통화에 그 값(하한 없음),
    없으면(None) 스냅샷 과거 추정치(hist['kappa'], M26. local이면 KRW는 KRW IRS 추정치 'KRW_irs')에 하한 KAPPA_FLOOR(M34),
    추정치가 없으면 0(Ho-Lee).
    """
    if p.rate_mean_reversion is not None:
        return {c: float(p.rate_mean_reversion) for c in ccys}
    est = (m.hist or {}).get("kappa", {})
    out = {}
    for c in ccys:
        k = est.get(f"{c}_irs" if local and c == "KRW" and f"{c}_irs" in est else c)
        out[c] = 0.0 if k is None else max(float(k), KAPPA_FLOOR)
    return out


def hw_sigma_scale(kappa: float, ref: float = REF_TENOR) -> float:
    """기준 만기 제로금리 변동성 = sigma x B(ref)/ref 를 유지하는 sigma 배수 = ref kappa / (1 - e^{-ref kappa}). kappa = 0이면 1."""
    if abs(kappa) < KAPPA_EPS:
        return 1.0
    return float(ref * kappa / (1 - np.exp(-ref * kappa)))


def factor_setup(m: MarketData, ccys: set, maturity: float, p: BankParams,
                 local: bool = False) -> tuple[list, dict, np.ndarray]:
    """(요인 이름, 금리 변동성(10년물 과거 추정 x 배수), 상관행렬). 금리 요인은 거래 통화 + KRW, 환율 요인은 KRW 외 통화.

    local=True (CCP 청산 원화 IRS 등): KRW 금리 변동성을 KRW IRS 10년물 추정치(r_KRW_irs)로 쓴다.
    kappa에 따른 요인 sigma 조정(hw_sigma_scale)은 simulate에서 한다.
    """
    labels = [f"r_{c}" for c in CCY_ORDER if c in ccys or c == "KRW"]
    labels += [f"fx_{c}" for c in CCY_ORDER if c in ccys and c != "KRW"]
    h = m.hist
    idx = {l: i for i, l in enumerate(h["labels"])}
    missing = [l for l in labels if l not in idx]
    if missing:
        raise ValueError(f"스냅샷 과거 추정(hist)에 {', '.join(missing)} 요인이 없다 (BRL은 M41 자료를 넣은 스냅샷 필요)")
    full = np.array(h["corr"])
    corr = np.array([[full[idx[a], idx[b]] for b in labels] for a in labels])
    for c in ("JPY", "BRL"):   # USDKRW-cKRW 상관은 USDc 내재변동성으로 역산 (M20·M41)
        if "fx_USD" in labels and f"fx_{c}" in labels:
            rho = m.implied_fx_corr(min(maturity, 10.0), c)
            if rho is not None:
                i, j = labels.index("fx_USD"), labels.index(f"fx_{c}")
                corr[i, j] = corr[j, i] = rho
    sigma = {l[2:]: h["sigma"].get(f"{l}_irs" if local else l, h["sigma"][l]) * p.rate_vol_scale
             for l in labels if l.startswith("r_")}
    return labels, sigma, _nearest_corr(corr)


KAPPA_EPS = 1e-12   # |kappa|가 이보다 작으면 0 (Ho-Lee)으로 본다. kappa < 0(발산하는 OU)도 OU 식이 그대로 성립한다


def _step_sd(sigma: float, kappa: float, dt: float) -> float:
    """한 구간 동안 OU 요인의 표준편차. kappa != 0: sigma sqrt((1 - e^{-2 kappa dt}) / (2 kappa)), 0이면 sigma sqrt(dt)."""
    if abs(kappa) < KAPPA_EPS:
        return sigma * np.sqrt(dt)
    return sigma * np.sqrt((1 - np.exp(-kappa * dt)**2) / (2 * kappa))


def _ou(z: np.ndarray, sigma: float, kappa: float, dt: float) -> tuple[np.ndarray, np.ndarray]:
    paths, steps = z.shape
    decay = np.exp(-kappa * dt)
    sd = _step_sd(sigma, kappa, dt)
    x = np.zeros((paths, steps + 1))
    for i in range(steps):
        x[:, i + 1] = x[:, i] * decay + sd * z[:, i]
    t = np.arange(steps + 1) * dt
    var = sigma**2 * (t if abs(kappa) < KAPPA_EPS else (1 - np.exp(-2 * kappa * t)) / (2 * kappa))
    return x, var


def fx_total_variance(m: MarketData, ccy: str, times: np.ndarray) -> np.ndarray:
    """시점별 환율 로그 총분산 V(t) = max_{s <= t} sigma(s)^2 s. 경로의 분산 증분과 드리프트가 모두 이 값을 쓴다.

    내재변동성 기간구조가 가파르게 역전되면 sigma(t)^2 t가 줄어드는 구간이 생긴다. 분산은 줄 수 없으므로 그 구간은 증분 0
    (앞선 최댓값 유지)으로 두고, 드리프트 -V/2도 같은 V로 맞춰 E[X(t)] = F(t)를 지킨다 (L-033). 총분산이 늘기만 하면 그대로다.
    """
    tv = np.array([m.term_vol(ccy, max(t, 1e-6)) ** 2 * t for t in times])
    return np.maximum.accumulate(tv)


def simulate(m: MarketData, ccys: set, horizon: float, p: BankParams, local: bool = False) -> Scenario:
    """0 ~ horizon을 같은 간격으로 나눈다. 간격은 dt 이하, 구간 수는 min_steps 이상.

    antithetic=True면 난수 절반을 만들고 부호를 바꾼 짝을 붙인다 (경로 i와 i + n/2가 짝).
    """
    n = max(int(np.ceil(horizon / p.dt - 1e-9)), p.min_steps)
    times = np.linspace(0.0, horizon, n + 1)
    dt = times[1] - times[0]
    labels, rate_vol, corr = factor_setup(m, ccys, horizon, p, local)
    kap = rate_kappas(m, rate_vol, p, local)
    sigma = {c: v * hw_sigma_scale(kap[c]) for c, v in rate_vol.items()}   # 10년 변동성 유지 (M26)
    rng = np.random.default_rng(p.seed)
    chol = np.linalg.cholesky(corr).T
    if p.antithetic:
        half = rng.standard_normal((p.n_paths // 2, n, len(labels))) @ chol
        z = np.concatenate([half, -half])
    else:
        z = rng.standard_normal((p.n_paths, n, len(labels))) @ chol
    n_paths = z.shape[0]

    x, var = {}, {}
    fx = {"KRW": np.ones((n_paths, n + 1))}
    fx_sd = {}
    for k, lab in enumerate(labels):
        kind, c = lab.split("_")
        if kind == "r":
            x[c], var[c] = _ou(z[:, :, k], sigma[c], kap[c], dt)
        else:
            tv = fx_total_variance(m, c, times)
            sd = np.sqrt(np.diff(tv))
            fx_sd[c] = sd
            w = np.hstack([np.zeros((n_paths, 1)), np.cumsum(z[:, :, k] * sd, axis=1)])
            fx[c] = m.fwd_fx(c, times)[None, :] * np.exp(w - 0.5 * tv[None, :])
    # quanto: 외화 금리 요인 평균을 -Cov(W_c, x_c)로 옮긴다. 공분산은 OU 감쇠를 따라 쌓인다
    for c, sd in fx_sd.items():
        if c not in x:
            continue
        kappa = kap[c]
        decay = np.exp(-kappa * dt)
        rho = corr[labels.index(f"r_{c}"), labels.index(f"fx_{c}")]
        sdx = _step_sd(sigma[c], kappa, dt)
        cov = np.zeros(n + 1)
        for i in range(n):
            cov[i + 1] = cov[i] * decay + rho * sd[i] * sdx
        x[c] = x[c] - cov[None, :]
    return Scenario(times, x, var, fx, kap, corr, labels, sigma, rate_vol)


def _b(tau: np.ndarray, kappa: float) -> np.ndarray:
    return tau if abs(kappa) < KAPPA_EPS else (1 - np.exp(-kappa * tau)) / kappa


LIVE_EPS = 1e-9   # 지급일 = t인 현금흐름은 아직 남은 것으로 본다


def nd_scale(leg: Leg, trade: Trade, m: MarketData) -> np.ndarray:
    """ND 다리 현금흐름 배수 (지급일별). 인도 거래(또는 USD 다리)는 1.

    고정일 t_f에 금액 x 환율로 USD 금액이 정해지고 결제일 t_p에 USD로 준다. 오늘 가치 = 금액 x F_c(t_f) x D_USD(t_p) (원화 기준
    선도로 환산) = 인도 가치 x [D_USD(t_p)/D_USD(t_f)] / [D_c(t_p)/D_c(t_f)]. 할인 커브는 다리의 담보 방식(disc_for)을 따른다.
    """
    sc = m.schedule(trade, leg)
    if not trade.nd or leg.ccy == ND_SETTLE:
        return np.ones_like(sc.pay)
    fix = cv.fixing_times(m.as_of, trade.product, trade.calendar_ccys, int(round(trade.maturity * 12)), leg.freq, leg.ccy)
    dc, du = m.disc_for(leg), m.disc_for(replace(leg, ccy=ND_SETTLE))
    return (du.df(sc.pay) / du.df(fix)) / (dc.df(sc.pay) / dc.df(fix))


def leg_amounts_today(leg: Leg, trade: Trade, m: MarketData) -> tuple[np.ndarray, np.ndarray]:
    """(지급 시점, 금액) 오늘 커브 기준. 변동 다리는 오늘의 선도로 추정. 만기 원금 포함(설정 시). ND는 nd_scale 반영."""
    sc = m.schedule(trade, leg)
    if leg.kind != "float":
        amt = fixed_amounts(leg, sc.accr)
    else:
        proj = m.proj[leg.ccy]
        amt = leg.notional * (proj.df(sc.start) / proj.df(sc.pay) - 1 + leg.rate * sc.accr)
    amt = np.array(amt, dtype=float)
    if leg.final_exchange:
        amt[-1] += leg.notional
    return sc.pay, amt * nd_scale(leg, trade, m)


def leg_value_paths(leg: Leg, trade: Trade, m: MarketData, s: Scenario,
                    include_principal: bool = True) -> np.ndarray:
    """(경로 x 시점) 다리 가치, 원화, 은행 기준 부호 포함.

    고정: 지급액 = 명목 x 금리 x 일수 비율 (+ 만기 원금)
    변동: 지급액 = 명목 x [P_proj(t,시작)/P_proj(t,지급) - 1 + 스프레드 x 일수 비율]
          이미 시작한 구간(시작 <= t)의 금리는 오늘의 선도로 고정했다고 본다 (근사).
    """
    disc = m.disc_for(leg)
    sc = m.schedule(trade, leg)
    pay, start, accr = sc.pay, sc.start, sc.accr
    fixed_all = fixed_amounts(leg, accr) if leg.kind != "float" else None
    nds = nd_scale(leg, trade, m)
    k = s.kappa[leg.ccy]
    out = np.zeros((s.x[leg.ccy].shape[0], len(s.times)))
    for i, t in enumerate(s.times):
        live = pay > t - LIVE_EPS
        if not live.any():
            continue
        p_i, st_i, ac_i = pay[live], start[live], accr[live]
        xt, vt = s.x[leg.ccy][:, i], s.var[leg.ccy][i]
        b = _b(np.maximum(p_i - t, 0.0), k)
        dfs = (disc.df(p_i) / disc.df(t))[None, :] * np.exp(-np.outer(xt, b) - 0.5 * b**2 * vt)
        if leg.kind != "float":
            amt = np.broadcast_to(fixed_all[live], dfs.shape).copy()
        else:
            proj = m.proj[leg.ccy]
            fwd_today = proj.df(st_i) / proj.df(p_i) - 1
            started = st_i <= t + 1e-9
            bs = _b(np.maximum(st_i - t, 0.0), k)
            ratio = (proj.df(np.maximum(st_i, t)) / proj.df(p_i))[None, :] * np.exp(
                -np.outer(xt, bs - b) - 0.5 * (bs**2 - b**2) * vt)
            simple = np.where(started[None, :], fwd_today[None, :], ratio - 1)
            amt = leg.notional * (simple + leg.rate * ac_i[None, :])
        if include_principal and leg.final_exchange:
            amt[:, -1] += leg.notional
        out[:, i] = (amt * nds[live] * dfs).sum(axis=1)
    return leg.sign * out * s.fx[leg.ccy]


def trade_value_paths(trade: Trade, m: MarketData, s: Scenario) -> np.ndarray:
    return sum(leg_value_paths(l, trade, m, s) for l in trade.legs)


def leg_value_today(leg: Leg, trade: Trade, m: MarketData) -> float:
    """t=0 다리 가치 (원화, 부호 포함)."""
    pay, amt = leg_amounts_today(leg, trade, m)
    return float(leg.sign * (amt * m.disc_for(leg).df(pay)).sum() * m.spot[leg.ccy])


def trade_value_today(trade: Trade, m: MarketData) -> float:
    return sum(leg_value_today(l, trade, m) for l in trade.legs)


RATE_BUMP = 1e-4   # 금리 요인 x 민감도의 중심차분 폭 (가치는 x에 대해 지수-아핀이라 오차 O(bump^2))


def mpor_sd(trade: Trade, m: MarketData, s: Scenario, hold: float) -> np.ndarray:
    """(경로 x 시점) 보유기간 hold(년, MPOR) 동안 거래 가치 변화의 표준편차 (원화, 정규 근사, M40).

    시점 t의 가치는 그 시점 상태(금리 요인 x_c, 환율 X_c)의 함수다. hold가 짧으면 dV ~ sum_k g_k dZ_k:
      g_r = dV/dx_c (중심차분),  g_fx = dV/dln X_c = 통화 c 다리들의 원화 가치
      Cov(dZ_a, dZ_b) = rho_ab sd_a sd_b,  sd_r = OU 한 구간 표준편차(sigma_c, kappa_c, hold),
      sd_fx = sqrt(V_c(t + hold) - V_c(t)) (총분산 증분, 시뮬레이션과 같은 V)
    격자 사이 가치 차분을 쓰지 않으므로 지급일의 현금흐름 낙폭이 섞이지 않는다.
    보유기간 중 지급되는 현금흐름(상대가 부도라 받지 못함)은 넣지 않는다 (근사).
    """
    labels = s.labels
    n = len(s.times)
    legs_by = {}
    for l in trade.legs:
        legs_by.setdefault(l.ccy, []).append(l)
    g = {}
    for c in [lab[2:] for lab in labels if lab.startswith("r_")]:
        if c not in legs_by:
            continue
        up = replace(s, x={**s.x, c: s.x[c] + RATE_BUMP})
        dn = replace(s, x={**s.x, c: s.x[c] - RATE_BUMP})
        g[f"r_{c}"] = sum(leg_value_paths(l, trade, m, up) - leg_value_paths(l, trade, m, dn)
                          for l in legs_by[c]) / (2 * RATE_BUMP)
    sd = {}
    for lab in labels:
        kind, c = lab.split("_")
        if kind == "r":
            sd[lab] = np.full(n, _step_sd(s.sigma[c], s.kappa[c], hold))
        else:
            if c not in legs_by:
                continue
            g[lab] = sum(leg_value_paths(l, trade, m, s) for l in legs_by[c])
            tv = fx_total_variance(m, c, s.times)
            tv_h = np.maximum(np.array([m.term_vol(c, t + hold) ** 2 * (t + hold) for t in s.times]), tv)
            sd[lab] = np.sqrt(tv_h - tv)
    keys = [k for k in labels if k in g]
    var = np.zeros_like(next(iter(g.values()))) if keys else np.zeros((s.x["KRW"].shape[0], n))
    for a in keys:
        for b in keys:
            rho = s.corr[labels.index(a), labels.index(b)]
            var += rho * (sd[a] * sd[b])[None, :] * g[a] * g[b]
    return np.sqrt(np.maximum(var, 0.0))


_PHI0 = 1.0 / math.sqrt(2 * math.pi)
_erfc = np.frompyfunc(math.erfc, 1, 1)


def gap_exposure(sd: np.ndarray, im=0.0) -> np.ndarray:
    """E[max(dV - IM, 0)], dV ~ N(0, sd^2). IM = 0이면 sd / sqrt(2 pi) (= 0.4 sd).
    IM > 0: sd phi(k) - IM (1 - Phi(k)), k = IM / sd (M40)."""
    sd = np.asarray(sd, dtype=float)
    im = np.broadcast_to(np.asarray(im, dtype=float), sd.shape)
    out = sd * _PHI0
    pos = (im > 0) & (sd > 0)
    if pos.any():
        k = im[pos] / sd[pos]
        tail = 0.5 * _erfc(k / math.sqrt(2)).astype(float)     # 1 - Phi(k)
        out = out.copy()
        out[pos] = sd[pos] * _PHI0 * np.exp(-0.5 * k * k) - im[pos] * tail
    return np.maximum(out, 0.0)


def _forward_of(pay: np.ndarray, amt: np.ndarray, ccy: str, disc, m: MarketData,
                times: np.ndarray) -> np.ndarray:
    """현금흐름(통화 ccy, 할인 disc)의 시점별 선도가치, 원화: fwd_fx(t) x sum_{지급 >= t} 금액 x D(지급)/D(t)."""
    pv = amt * disc.df(pay)
    out = np.array([pv[pay > t - LIVE_EPS].sum() / disc.df(t) for t in times])
    return out * m.fwd_fx(ccy, times)


def trade_forward_value(trade: Trade, m: MarketData, times: np.ndarray) -> np.ndarray:
    """오늘 커브로 본 시점별 기대 가치 (원화). 시뮬레이션 평균 E[V(t)]의 해석적 값 (quanto·볼록성 무시)."""
    out = np.zeros_like(times)
    for leg in trade.legs:
        pay, amt = leg_amounts_today(leg, trade, m)
        out += leg.sign * _forward_of(pay, amt, leg.ccy, m.disc_for(leg), m, times)
    return out


def remaining_value_ratio(leg: Leg, trade: Trade, m: MarketData, times: np.ndarray) -> np.ndarray:
    """첫날 이익(비현금 부분)이 시점별로 얼마나 미수로 남아 있는지의 비율 G(t)/G(0). 오늘 커브 기준.

    라인피 현금흐름(통화스왑·IRS: 조정 다리 쿠폰의 금리 1단위분, FX 선도: 만기 KRW 금액)의
    원화 선도가치 / 오늘 가치. 수수료가 쿠폰으로 들어오며 줄고, 남은 부분에는 이자가 붙는다.
    """
    if trade.product == "FXFWD":   # 가격 통화 다리 (KRW, 없으면 USD가 아닌 다리)
        k = trade.legs[price_leg(trade)]
        pay = m.schedule(trade, k).pay[-1:]
        amt, ccy, disc = np.ones(1), k.ccy, m.disc_for(k)
    else:
        sc = m.schedule(trade, leg)
        pay, amt, ccy, disc = sc.pay, sc.accr, leg.ccy, m.disc_for(leg)
        if leg.kind == "zero":   # 제로 다리의 라인피는 만기 한 번에 들어온다
            pay, amt = pay[-1:], np.ones(1)
    fwd = _forward_of(pay, amt, ccy, disc, m, times)
    return fwd / fwd[0] if fwd[0] else np.zeros_like(times)


def receivable_df(leg: Leg, trade: Trade, m: MarketData, times: np.ndarray) -> np.ndarray:
    """미수 G(t)(remaining_value_ratio의 원화 선도가치)가 이자로 불어나는 할인계수 D_g(t). 구간 금리 r_d = -d ln D_g / dt.

    원화 선도가치 = F_c(t) x sum_{지급 >= t} a x D_c(지급) / D_c(t) = S_c x sum a D_c(지급) / [D_c(t) x S_c / F_c(t)] 이므로
    D_g(t) = D_c(t) x S_c / F_c(t). KRW 다리면 그 다리 할인 커브, USD 담보 외화 다리면 USD 담보 KRW 커브,
    KRW 담보 외화 다리면 CD 커브가 된다. FX 선도는 KRW 다리.
    """
    if trade.product == "FXFWD":
        leg = trade.legs[price_leg(trade)]
    d = m.disc_for(leg).df(times)
    if leg.ccy == "KRW":
        return d
    return d * m.spot[leg.ccy] / m.fwd_fx(leg.ccy, times)


def accreted_factor(trade: Trade, m: MarketData, times: np.ndarray, average: bool) -> np.ndarray:
    """제로 다리의 누적 원금 / 원금. 지급일 사이는 선형. average=True면 [t, 만기] 평균 (SA-CCR: 원금이 변하는 거래는
    잔존 기간 평균 명목), False면 t 시점 값 (CEM 비교용). 제로 다리가 없으면 1."""
    times = np.asarray(times, dtype=float)
    zl = next((l for l in trade.legs if l.kind == "zero"), None)
    if zl is None:
        return np.ones_like(times)
    sc = m.schedule(trade, zl)
    knots = np.concatenate([[sc.start[0]], sc.pay])
    f = np.concatenate([[1.0], np.cumprod(period_growth(zl, sc.accr))])
    if not average:
        return np.interp(times, knots, f)
    cum = np.concatenate([[0.0], np.cumsum(np.diff(knots) * (f[:-1] + f[1:]) / 2)])
    end = knots[-1]
    tt = np.clip(times, knots[0], end)
    j = np.clip(np.searchsorted(knots, tt, side="right") - 1, 0, len(knots) - 2)   # tt가 속한 구간
    ft = np.interp(tt, knots, f)
    rest = (knots[j + 1] - tt) * (ft + f[j + 1]) / 2 + (cum[-1] - cum[j + 1])   # f가 구간 안에서 선형이라 정확
    span = end - tt
    return np.where(span > 1e-9, rest / np.maximum(span, 1e-12), f[-1])


def leg_annuity_krw(leg: Leg, trade: Trade, m: MarketData) -> float:
    """다리 금리 1(=100%)당 현재가치, 원화. 수수료 bp 환산에 쓴다."""
    sc = m.schedule(trade, leg)   # d(지급액)/dr x DF (제로: 만기 한 번, BUS/252: 지수 복리 미분. trade.rate_derivative)
    d = rate_derivative(leg, sc.accr) * nd_scale(leg, trade, m)
    return float((d * m.disc_for(leg).df(sc.pay)).sum() * m.spot[leg.ccy])
