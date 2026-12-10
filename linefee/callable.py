"""콜러블 스왑·예금 (DECISIONS M31~M33).

구조
    고객 거래: 콜러블 스왑(은행이 콜 보유) 또는 예금(은행이 조기상환권 보유). 이표(고정) 또는 제로.
    헤지: 딜러와 콜러블 스왑(딜러가 콜 보유). 딜러가 시장 기준으로 최적 콜하고, 은행은 같은 날 고객 거래를 콜한다.

옵션 모형 (가격·행사 판단)
    1요인 Gaussian(LGM = Hull-White). 평균회귀 kappa는 노출 시뮬레이션과 같은 과거 추정치(M26),
    변동성 sigma(t)는 콜일마다 구간 상수로 co-terminal ATM 스왑션 정규 변동성에 맞춘다 (M32).
        H(t) = (1 - e^{-kt}) / k,   zeta(t) = int_0^t sigma(s)^2 e^{2ks} ds,  x(t) ~ N(0, zeta(t)) (수치재 측도에서 표류 없음)
        P(t,T|x) = P(0,T)/P(0,t) exp(-(H_T - H_t) x - (H_T^2 - H_t^2) zeta_t / 2)
        수치재 N(t,x) = exp(H_t x + H_t^2 zeta_t / 2) / P(0,t)
    추정 커브는 같은 요인으로 움직인다 (베이시스 고정, 엔진과 같음). 콜일만으로 거꾸로 풀어
    옵션 가치 O(t, x) = 콜러블 가치 - 기초 스왑 가치와 딜러의 행사 영역을 구한다.
        x는 수치재 측도에서 표류 없는 가우스라 콜일 t_{j+1} -> t_j 전이는 분산 zeta(t_{j+1}) - zeta(t_j)의 합성곱 한 번이다.
        합성곱은 x 격자 값의 구간 선형 보간(격자 밖은 끝값)의 가우스 기대값을 해석식으로 구한다 (등간격 격자의 고정 커널).
        시뮬레이션 시점 t (t_j < t < t_{j+1}) 값은 다음 콜일 t_{j+1}의 결정 직후 값(수치재로 나눈 값)에서
        zeta(t_{j+1}) - zeta(t) 합성곱 한 번으로 얻는다 (콜일 사이 시점을 이어 붙이지 않으므로 보간 오차가 쌓이지 않는다).
        x 격자 간격은 첫 콜일 표준편차 / X_PER_SD, 범위는 +-X_RANGE x sd(만기).

노출 경로 연결
    노출 경로는 기존 시뮬레이션(과거 변동성)이다. 경로마다 헤지 기초 스왑 가치(엔진 값)와 같은 값을 주는 x^를 옵션 모형에서 찾아
    (기초 가치가 x에 단조), 그 x^에서 옵션 가치와 행사 여부를 읽는다. 경로 가치 = 엔진 기초 가치 + O(t, x^), 콜된 경로는 그 뒤 0.
    콜 판단은 콜일에 가장 가까운 시뮬레이션 시점에서 한다 (격자 간격 이내 근사).
"""
import hashlib
import math
from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np

from .engine import rate_kappas, trade_value_paths, trade_value_today
from .market import MarketData, swaption_vol
from .trade import BankParams, Trade, fixed_amounts, zero_accrual
from .trade import deposit_hedge as _deposit_hedge

K_EPS = 1e-10


def _root(f, lo: float, hi: float, tol: float = 1e-9) -> float:
    """f(lo) <= 0 <= f(hi)인 구간에서 이분법 (scipy 없이)."""
    flo = f(lo)
    for _ in range(100):
        mid = (lo + hi) / 2
        fm = f(mid)
        if (fm <= 0) == (flo <= 0):
            lo, flo = mid, fm
        else:
            hi = mid
        if hi - lo < tol:
            break
    return (lo + hi) / 2


# 거꾸로 풀기 x 격자: 간격 = sd(첫 콜일) / X_PER_SD, 범위 +-X_RANGE x sd(만기), 점 수는 [X_MIN_POINTS, X_MAX_POINTS] (홀수)
X_PER_SD = 10
X_RANGE = 7.0
X_MIN_POINTS = 241
X_MAX_POINTS = 4001
CONV_SD = 10.0      # 합성곱 커널을 전이 표준편차의 +-CONV_SD배에서 자른다 (밖의 가중치 < 1e-22)
GH_N = 48           # Gauss-Hermite 점 수 (보정용 스왑션 가격)
_GH_Y, _GH_W = np.polynomial.hermite.hermgauss(GH_N)
_ERF = np.frompyfunc(math.erf, 1, 1)


def _h(t, k: float):
    t = np.asarray(t, dtype=float)
    return t if abs(k) < K_EPS else (1 - np.exp(-k * t)) / k


@dataclass
class Lgm:
    kappa: float
    knots: np.ndarray       # 0, t_1, ..., t_K (sigma 구간 끝)
    sigma: np.ndarray       # 구간별 sigma (len = len(knots) - 1), 마지막 구간 이후는 마지막 값

    def zeta(self, t) -> np.ndarray:
        t = np.atleast_1d(np.asarray(t, dtype=float))
        k = self.kappa
        out = np.zeros_like(t)
        edges = np.append(self.knots, np.inf)
        sig = np.append(self.sigma, self.sigma[-1])
        for a, b, s in zip(edges[:-1], edges[1:], sig):
            lo, hi = np.minimum(t, a), np.minimum(t, b)
            if abs(k) < K_EPS:
                out += s**2 * (hi - lo)
            else:
                out += s**2 * (np.exp(2 * k * hi) - np.exp(2 * k * lo)) / (2 * k)
        return out


# ---------------------------------------------------------------------------
# 현금흐름 가치 (모형, 통화 단위, 은행 기준 부호)
# ---------------------------------------------------------------------------
def underlying(trade: Trade, m: MarketData, t: float, xs: np.ndarray, zeta_t: float, kappa: float,
               after: bool) -> np.ndarray:
    """t 시점 x 격자에서 기초 거래의 가치. after=True면 지급일 > t, False면 지급일 >= t (t 당일 지급 포함, 엔진과 같음)."""
    ht = _h(t, kappa)
    total = np.zeros_like(xs)
    for leg in trade.legs:
        sc = m.schedule(trade, leg)
        pay, start, accr = sc.pay, sc.start, sc.accr
        live = pay > t + 1e-9 if after else pay > t - 1e-9
        if not live.any():
            continue
        disc = m.disc_for(leg)
        p_i = pay[live]
        hp = _h(p_i, kappa)
        dfs = (disc.df(p_i) / disc.df(t))[None, :] * np.exp(-np.outer(xs, hp - ht) - 0.5 * (hp**2 - ht**2) * zeta_t)
        if leg.kind != "float":
            amt = np.broadcast_to(fixed_amounts(leg, accr)[live], dfs.shape).copy()
        else:
            proj = m.proj[leg.ccy]
            s_i, a_i = start[live], accr[live]
            started = s_i < t - 1e-9      # t에 시작하는 구간은 t의 x로 고정된다
            fwd_today = proj.df(s_i) / proj.df(p_i) - 1
            sm = np.maximum(s_i, t)
            hs = _h(sm, kappa)
            ratio = (proj.df(sm) / proj.df(p_i))[None, :] * np.exp(np.outer(xs, hp - hs) + 0.5 * (hp**2 - hs**2) * zeta_t)
            simple = np.where(started[None, :], fwd_today[None, :], ratio - 1)
            amt = leg.notional * (simple + leg.rate * a_i[None, :])
        if leg.final_exchange:
            amt[:, -1] += leg.notional
        total += leg.sign * (amt * dfs).sum(axis=1)
    return total


def call_leg(trade: Trade):
    return next(l for l in trade.legs if l.kind in ("fixed", "zero"))


def call_times(trade: Trade, m: MarketData) -> tuple[np.ndarray, np.ndarray]:
    """(콜일 시점, 그 다리 지급 순번). 시작일부터 first년 이후의 고정·제로 다리 지급일 중 연 freq회, 만기일 제외.

    콜 금지 기간은 조정 전 지급일의 개월 수로 판정한다. 조정한 날짜(ACT/365 년)로 재면 기념일이 월말 주말로 당겨지거나(364일)
    첫 분기가 90·91일일 때 첫 콜일이 빠진다. 일정(curves.schedule)은 조정 전 만기일에서 거꾸로 12/freq개월씩 잡으므로
    i번째 지급일의 조정 전 날짜는 시작일 + (만기 개월 - (n - 1 - i) x 12/freq)개월이다. 앞 stub이 있어도 맞다
    (지급 순번 (i+1)/freq로 세면 stub을 한 구간으로 세어 콜 금지 기간보다 먼저 콜일이 생긴다).
    """
    leg = call_leg(trade)
    sc = m.schedule(trade, leg)
    step = max(int(round(leg.freq / max(trade.call.freq, 1))), 1)
    n = len(sc.pay)
    months = int(round(trade.maturity * 12)) - (n - 1 - np.arange(n)) * (12 // leg.freq)
    idx = [i for i in range(n - 1)
           if (i + 1) % step == 0 and months[i] >= trade.call.first * 12 - 1e-6]
    return sc.pay[idx], np.array(idx, dtype=int)


def exercise_value(trade: Trade, m: MarketData, k_idx: int) -> float:
    """콜일(call_leg 지급 순번 k_idx)에 콜되면 주고받는 금액 (은행 기준, 통화 단위). 정기 지급분은 따로 (기초 가치에 있음).

    이표 스왑: 0. 제로 스왑: 그때까지 누적 이자 N x (누적 - 1). 예금: 원금(이표) 또는 원금 x 누적(제로).
    """
    v = 0.0
    for leg in trade.legs:
        if leg.kind == "zero":
            sc = m.schedule(trade, leg)
            f = zero_accrual(leg, sc.accr, k_idx)
            v += leg.sign * leg.notional * (f - (0.0 if leg.final_exchange else 1.0))
        elif leg.kind == "fixed" and leg.final_exchange:
            v += leg.sign * leg.notional
    return v


# ---------------------------------------------------------------------------
# 보정 (co-terminal ATM 스왑션)
# ---------------------------------------------------------------------------
def _payer_parts(trade: Trade, m: MarketData, t: float, xs, zeta_t, kappa):
    """t 이후 co-terminal 표준 스왑(고정 = 콜 다리 일정의 이표, 변동 = 거래의 변동 다리)의 (변동 가치, 연금). 원금 1 기준."""
    leg = call_leg(trade)
    flt = next(l for l in trade.legs if l.kind == "float")
    unit = Trade([replace(flt, notional=1.0, rate=0.0, direction="receive", final_exchange=False)], trade.maturity,
                 trade.product)
    fl = underlying(unit, m, t, xs, zeta_t, kappa, after=True)
    ann_leg = replace(leg, kind="fixed", notional=1.0, rate=1.0, direction="receive", final_exchange=False)
    ann = underlying(Trade([ann_leg], trade.maturity, trade.product), m, t, xs, zeta_t, kappa, after=True)
    return fl, ann


def _fit_sigma(trade: Trade, m: MarketData, kappa: float, times: np.ndarray, sig_before: list, k: int,
               vol_factor: float = 1.0) -> float:
    """k번째 콜일의 co-terminal ATM 스왑션(시장 변동성 x vol_factor)에 맞는 구간 sigma (앞 구간 sigma는 고정)."""
    ccy = call_leg(trade).ccy
    disc = m.disc_for(call_leg(trade))
    end = m.end_time(trade)
    tk = float(times[k])
    fl0, an0 = _payer_parts(trade, m, tk, np.zeros(1), 0.0, kappa)
    f0 = float(fl0[0] / an0[0])                     # 선도 스왑금리
    a0 = float(an0[0] * disc.df(tk))                # 오늘 가치 연금
    vol = swaption_vol(m, ccy, tk, end - tk) * vol_factor
    target = a0 * vol * np.sqrt(tk) / np.sqrt(2 * np.pi)
    y, w = _GH_Y, _GH_W

    def price(s):
        lg = Lgm(kappa, np.append([0.0], times[: k + 1]), np.append(sig_before, s))
        z = float(lg.zeta(tk)[0])
        xq = np.sqrt(2 * z) * y
        fl, an = _payer_parts(trade, m, tk, xq, z, kappa)
        payoff = np.maximum(fl - f0 * an, 0.0)
        ht = float(_h(tk, kappa))
        numer = np.exp(ht * xq + 0.5 * ht**2 * z) / disc.df(tk)
        return float(np.sum(w * payoff / numer) / np.sqrt(np.pi)) - target

    lo, hi = 1e-6, 0.05
    if price(lo) > 0:
        return lo
    if price(hi) < 0:
        return hi
    return _root(price, lo, hi)


def calibrate(trade: Trade, m: MarketData, kappa: float, times: np.ndarray) -> Lgm:
    """콜일마다 co-terminal ATM 스왑션(만기 = 콜일, 기간 = 거래 만기 - 콜일)에 sigma를 차례로 맞춘다."""
    sig = []
    for k in range(len(times)):
        sig.append(_fit_sigma(trade, m, kappa, times, sig, k))
    return Lgm(kappa, np.append([0.0], times), np.array(sig))


# ---------------------------------------------------------------------------
# 거꾸로 풀기
# ---------------------------------------------------------------------------
@lru_cache(maxsize=4096)
def _kernel(s: float, dx: float, width: float) -> np.ndarray:
    """간격 dx 격자의 삼각(hat) 기저 하나를 N(0, s^2)로 흐린 가중치 w[d], d = -W..W (격자 칸).

    삼각 기저 = ((y + dx)^+ - 2 y^+ + (y - dx)^+) / dx 이고 E[(u + sZ)^+] = u Phi(u/s) + s phi(u/s) 이므로 해석식이다.
    """
    n = int(math.ceil(width * s / dx)) + 1
    d = dx * np.arange(-n, n + 1, dtype=float)

    def ramp(u):
        z = u / s
        cdf = 0.5 * (1.0 + _ERF(z / math.sqrt(2.0)).astype(float))
        return u * cdf + s * np.exp(-0.5 * z * z) / math.sqrt(2 * math.pi)

    w = (ramp(d + dx) - 2 * ramp(d) + ramp(d - dx)) / dx
    w = np.maximum(w, 0.0)
    return w / w.sum()


def _conv(f: np.ndarray, xs: np.ndarray, dz: float) -> np.ndarray:
    """E[f~(x + sqrt(dz) Z)], f~ = 격자 값 f의 구간 선형 보간(격자 밖은 끝값). xs는 등간격.

    보간 함수의 가우스 기대값을 해석식 커널로 정확히 구한다 (적분 점이 없다). 끝값 연장은 양끝을 커널 폭만큼 덧대어 처리한다.
    """
    if dz <= 0:
        return f
    dx = float(xs[1] - xs[0])
    w = _kernel(float(np.sqrt(dz)), dx, CONV_SD)
    n = (len(w) - 1) // 2
    fp = np.concatenate([np.full(n, f[0]), f, np.full(n, f[-1])])
    return np.convolve(fp, w, mode="valid")


@dataclass
class Solved:
    lgm: Lgm
    xs: np.ndarray
    grid: np.ndarray                 # 풀이 시점
    calls: np.ndarray                # 콜일 시점
    call_idx: np.ndarray             # 콜 다리 지급 순번
    exercise: list                   # 콜일별 행사 영역 (bool, x 격자)
    option: dict                     # "hedge"·"client" -> (시점 x 격자) 옵션 가치 O (통화 단위)
    option_call: dict                # 같은 키 -> (콜일 x 격자) 콜일 결정 직후 O
    u_hedge: np.ndarray              # (시점 x 격자) 헤지 기초 가치 (지급일 >= t), 경로 연결용


def _induct(trade: Trade, m: MarketData, lgm: Lgm, xs, grid, calls, call_idx, decide: bool, exercise=None):
    """옵션 가치 O를 거꾸로 푼다. decide=True면 딜러(헤지 콜 보유자) 기준 행사 영역을 만들고, 아니면 주어진 영역을 따른다.

    콜일만으로 푼다: 콜일 t_{j+1} -> t_j는 합성곱 한 번. grid의 다른 시점 t는 다음 콜일의 결정 직후 값에서 합성곱 한 번
    (마지막 콜일 뒤는 0, 콜일과 같은 시점은 결정 직후 값). grid는 calls를 포함해야 하고 xs는 등간격이다.
    """
    k = lgm.kappa
    disc = m.disc_for(call_leg(trade))
    zeta = lgm.zeta(grid)
    h = _h(grid, k)
    numer = np.exp(np.outer(h, xs) + 0.5 * (h**2 * zeta)[:, None]) / disc.df(grid)[:, None]
    out = np.zeros((len(grid), len(xs)))
    out_call = np.zeros((len(calls), len(xs)))
    ex_list = [None] * len(calls) if decide else exercise
    if not len(calls):
        return out, out_call, ex_list
    g_round = np.round(np.asarray(grid, dtype=float), 10)
    c_round = np.round(np.asarray(calls, dtype=float), 10)
    gi = {float(t): i for i, t in enumerate(g_round)}
    call_g = [gi[float(t)] for t in c_round]
    after = [None] * len(calls)                 # 콜일 결정 직후 O / 수치재
    for j in range(len(calls) - 1, -1, -1):
        i = call_g[j]
        if j == len(calls) - 1:
            o = np.zeros(len(xs))
        else:
            o = _conv(after[j + 1], xs, zeta[call_g[j + 1]] - zeta[i]) * numer[i]
        u_after = underlying(trade, m, grid[i], xs, zeta[i], k, after=True)
        ex_v = exercise_value(trade, m, int(call_idx[j]))
        if decide:
            cont = u_after + o
            holder_bank = trade.call.holder == "bank"
            ex_list[j] = (ex_v > cont) if holder_bank else (cont > ex_v)
        o = np.where(ex_list[j], ex_v - u_after, o)
        out_call[j] = o
        out[i] = o
        after[j] = o / numer[i]
    nxt = np.searchsorted(c_round, g_round, side="left")    # t 이상인 첫 콜일
    is_call = set(call_g)
    for i in range(len(grid)):
        j = int(nxt[i])
        if i in is_call or j >= len(calls):
            continue
        out[i] = _conv(after[j], xs, zeta[call_g[j]] - zeta[i]) * numer[i]
    return out, out_call, ex_list


def x_grid(lgm: Lgm, calls: np.ndarray, end: float) -> np.ndarray:
    """거꾸로 풀기 x 격자 (등간격, 0 포함). 간격 sd(첫 콜일) / X_PER_SD, 범위 +-X_RANGE x sd(만기)."""
    sd_end = float(np.sqrt(max(lgm.zeta(end)[0], 1e-12)))
    half = X_RANGE * sd_end
    if len(calls):
        sd1 = float(np.sqrt(max(lgm.zeta(calls[0])[0], 1e-24)))
        n_half = int(math.ceil(half / (sd1 / X_PER_SD)))
    else:
        n_half = 0
    n = min(max(2 * n_half + 1, X_MIN_POINTS), X_MAX_POINTS)
    n += 1 - n % 2
    return np.linspace(-half, half, n)


def solve(client: Trade, hedge: Trade, m: MarketData, p: BankParams, sim_times: np.ndarray | None = None) -> Solved:
    """딜러 행사 영역과 두 거래의 옵션 가치를 푼다. hedge가 행사 판단 거래 (콜 보유자 = 딜러)."""
    ccy = call_leg(hedge).ccy
    kappa = rate_kappas(m, [ccy], p, local=True)[ccy]
    calls, call_idx = call_times(hedge, m)
    end = max(m.end_time(hedge), m.end_time(client))
    lgm = calibrate(hedge, m, kappa, calls) if len(calls) else Lgm(kappa, np.array([0.0, end]), np.array([0.0]))
    xs = x_grid(lgm, calls, end)
    if sim_times is None:   # 시뮬레이션과 같은 격자 (engine.simulate: 간격 dt 이하, 구간 min_steps 이상) -> 거래일 가치가 run과 같다
        n = max(int(np.ceil(end / p.dt - 1e-9)), p.min_steps)
        sim_times = np.linspace(0.0, end, n + 1)
    pts = [0.0] + list(calls) + [float(t) for t in sim_times if t <= end + 1e-9]
    grid = np.unique(np.round(np.array(pts), 10))
    oh, oh_call, ex = _induct(hedge, m, lgm, xs, grid, calls, call_idx, decide=True)
    oc, oc_call, _ = _induct(client, m, lgm, xs, grid, calls, call_idx, decide=False, exercise=ex)
    zeta = lgm.zeta(grid)
    uh = np.vstack([underlying(hedge, m, t, xs, z, kappa, after=False) for t, z in zip(grid, zeta)])
    return Solved(lgm, xs, grid, calls, call_idx, ex, {"hedge": oh, "client": oc},
                  {"hedge": oh_call, "client": oc_call}, uh)


def _at0(sol: Solved, key: str) -> float:
    return float(np.interp(0.0, sol.xs, sol.option[key][0]))


def deposit_cash(trade: Trade, m: MarketData) -> float:
    """예금형: 거래일(시작일)에 받는 원금의 원화 가치."""
    if trade.form != "deposit":
        return 0.0
    leg = trade.legs[0]
    t0 = m.schedule(trade, leg).start[0]
    return float(leg.notional * m.disc_for(leg).df(t0) * m.spot[leg.ccy])


def values_today(client: Trade, hedge: Trade, m: MarketData, p: BankParams) -> tuple[float, float, Solved]:
    """(고객 가치, 헤지 가치, 풀이) 원화. 기초 가치 + 옵션 가치 (+ 예금 원금)."""
    sol = solve(client, hedge, m, p)
    ccy = call_leg(hedge).ccy
    vc = trade_value_today(client, m) + _at0(sol, "client") * m.spot[ccy] + deposit_cash(client, m)
    vh = trade_value_today(hedge, m) + _at0(sol, "hedge") * m.spot[ccy]
    return vc, vh, sol


def decision_trade(client: Trade) -> Trade:
    """고객 거래만 있을 때 딜러 판단 기준이 되는 헤지 (라인피 전 고객 거래의 미러, 예금은 같은 쿠폰의 콜러블 스왑)."""
    if client.form == "deposit":
        return deposit_hedge(client)
    return client.mirrored()


deposit_hedge = _deposit_hedge   # trade.deposit_hedge (BTB 헤지)


def client_value_today(client: Trade, m: MarketData, p: BankParams, hedge: Trade | None = None) -> float:
    return values_today(client, hedge or decision_trade(client), m, p)[0]


def unit_value(trade: Trade, side: str, m: MarketData, p: BankParams, hedge: Trade | None = None,
               h: float = 1e-4) -> float:
    """조정 단위 1(금리 100%)의 원화 가치 (콜 반영). trade를 favoured(side, h)로 바꿨을 때 가치 변화 / h.
    행사 영역은 딜러 판단(hedge)으로 고정한다. side="hedge"면 헤지 거래 자체를 바꾼다 (딜러 판단도 따라 바뀜)."""
    if side == "hedge":
        base = values_today(trade, hedge, m, p)[1]   # 여기서 trade는 고객 거래, hedge를 바꾼다
        return (values_today(trade, hedge.favoured("pay", h), m, p)[1] - base) / h
    hd = hedge or decision_trade(trade)
    sol = solve(trade, hd, m, p)
    ccy = call_leg(hd).ccy
    bumped = trade.favoured("receive", h)
    oc, _, _ = _induct(bumped, m, sol.lgm, sol.xs, sol.grid, sol.calls, sol.call_idx, decide=False, exercise=sol.exercise)
    v1 = trade_value_today(bumped, m) + float(np.interp(0.0, sol.xs, oc[0])) * m.spot[ccy]
    v0 = trade_value_today(trade, m) + _at0(sol, "client") * m.spot[ccy]
    return (v1 - v0) / h


def par_hedge(client: Trade, m: MarketData, p: BankParams, dealer=None) -> Trade:
    """딜러 라인 콜러블 Par 헤지: 미러(예금은 같은 쿠폰의 콜러블 스왑)의 고정·제로 금리를 바꿔 콜 반영 가치 0으로."""
    from .trade import collateralised
    hedge = collateralised(decision_trade(client), dealer)
    idx = next(i for i, l in enumerate(hedge.legs) if l.kind in ("fixed", "zero"))

    def f(r):
        legs = list(hedge.legs)
        legs[idx] = replace(legs[idx], rate=r)
        h = replace(hedge, legs=legs)
        return values_today(client, h, m, p)[1], h

    r0 = hedge.legs[idx].rate
    v0, _ = f(r0)
    v1, _ = f(r0 + 1e-4)
    r = r0 - v0 * 1e-4 / (v1 - v0)
    for _ in range(4):
        v, h = f(r)
        v2, _ = f(r + 1e-5)
        if abs(v) < 1.0:
            break
        r -= v * 1e-5 / (v2 - v)
    return f(r)[1]


# ---------------------------------------------------------------------------
# 노출 경로
# ---------------------------------------------------------------------------
@dataclass
class PathResult:
    values: dict           # "고객"·"딜러" -> (경로 x 시점) 원화
    alive: np.ndarray      # (경로 x 시점) 콜 전이면 1
    v0_client: float
    v0_hedge: float
    call_prob: np.ndarray  # 콜일별 누적 콜 확률 (시뮬레이션 측도)
    sol: Solved


def deal_paths(client: Trade, hedge: Trade, m: MarketData, s, p: BankParams) -> PathResult:
    """콜 반영 경로 가치. s: engine.Scenario."""
    ccy = call_leg(hedge).ccy
    sol = solve(client, hedge, m, p, s.times)
    fx = s.fx[ccy]
    base = {"고객": trade_value_paths(client, m, s), "딜러": trade_value_paths(hedge, m, s)}
    uh_path = base["딜러"] / fx
    n_paths, n_t = uh_path.shape
    gi = {round(float(t), 10): i for i, t in enumerate(sol.grid)}
    decide_at = {}
    for j, tk in enumerate(sol.calls):
        i = int(np.argmin(np.abs(s.times - tk)))
        decide_at.setdefault(i, []).append(j)
    alive = np.ones(n_paths, dtype=bool)
    alive_all = np.ones((n_paths, n_t))
    out = {k: np.zeros_like(v) for k, v in base.items()}
    keymap = {"고객": "client", "딜러": "hedge"}
    for i, t in enumerate(s.times):
        g = gi.get(round(float(t), 10))
        if g is None:      # 거래 만기 뒤 시점
            continue
        u = sol.u_hedge[g]
        order = np.argsort(u)
        us = u[order]
        if us[-1] - us[0] > 1e-9:
            xhat = np.interp(uh_path[:, i], us, sol.xs[order])
        else:
            xhat = np.zeros(n_paths)
        js = decide_at.get(i, [])
        for name in out:
            if js:
                o = np.interp(xhat, sol.xs, sol.option_call[keymap[name]][js[-1]])
            else:
                o = np.interp(xhat, sol.xs, sol.option[keymap[name]][g])
            out[name][:, i] = np.where(alive, base[name][:, i] + o * fx[:, i], 0.0)
        alive_all[:, i] = alive
        for j in js:
            ex = np.interp(xhat, sol.xs, sol.exercise[j].astype(float)) > 0.5
            alive = alive & ~ex
    call_prob = np.array([1 - alive_all[:, min(int(np.argmin(np.abs(s.times - tk))) + 1, n_t - 1)].mean()
                          for tk in sol.calls])
    vc = trade_value_today(client, m) + _at0(sol, "client") * m.spot[ccy] + deposit_cash(client, m)
    vh = trade_value_today(hedge, m) + _at0(sol, "hedge") * m.spot[ccy]
    return PathResult(out, alive_all, vc, vh, call_prob, sol)


# ---------------------------------------------------------------------------
# SIMM vega (헤지 IM용)
# ---------------------------------------------------------------------------
VEGA_BUMP = 0.01     # 변동성 상대 1% (SIMM vega 위험 노출 = sigma x dV/dsigma ~ (V(sigma(1+h)) - V) / h)
_VEGA_CACHE: dict = {}


def _curve_bytes(c) -> bytes:
    """커브 노드 값 (Curve: 시점·로그 할인계수, ProductCurve: 구성 커브)."""
    if hasattr(c, "logdf"):
        return np.asarray(c.times, float).tobytes() + np.asarray(c.logdf, float).tobytes()
    return b"|".join(_curve_bytes(getattr(c, k)) for k in ("a", "b", "c"))


def _vega_key(hedge: Trade, m: MarketData, p: BankParams, times: np.ndarray) -> str:
    """vega_profile 캐시 키: 헤지, 평가일·출처, 그 통화 스왑션 격자 내용, 할인·추정 커브 노드 값, 풀이에 쓰는 kappa, 시점."""
    ccy = call_leg(hedge).ccy
    hsh = hashlib.sha1()
    g = m.swpt.get(ccy) or {}
    for k in ("exp", "ten", "vol"):
        hsh.update(np.asarray(g.get(k, []), float).tobytes())
    for leg in hedge.legs:
        hsh.update(_curve_bytes(m.disc_for(leg)))
        if leg.kind == "float":
            hsh.update(_curve_bytes(m.proj[leg.ccy]))
    kappa = rate_kappas(m, [ccy], p, local=True)[ccy]
    return repr((hedge, m.source, m.as_of, hsh.hexdigest(), float(kappa), tuple(np.round(times, 10))))


def vega_profile(hedge: Trade, m: MarketData, p: BankParams, times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(콜일, 시점 x 콜일 vega 위험 노출). 은행 기준 헤지 가치, 통화 단위, 선도 경로(x = 0)에서 콜 전 조건부.

    콜일 k의 co-terminal 스왑션 변동성만 상대 1% 올리고(k 이후 구간 sigma를 다시 맞춰 다른 스왑션 가격은 그대로) 딜러 행사를 다시 풀어
    시점별 가치 변화 / 1%를 구한다. SIMM IR vega는 만기(= 콜일 - t) vertex로 나눈다 (regcap.simm_im).
    같은 헤지·시장·격자면 다시 계산하지 않는다 (손익분기 반복에서 헤지는 그대로).
    """
    global _VEGA_CACHE
    key = _vega_key(hedge, m, p, times)
    hit = _VEGA_CACHE.get(key)
    if hit is not None:
        return hit
    sol = solve(hedge.mirrored(), hedge, m, p, times)
    calls, idx = sol.calls, sol.call_idx
    gi = {round(float(t), 10): i for i, t in enumerate(sol.grid)}
    rows = [gi.get(round(float(t), 10)) for t in times]
    base = np.array([np.interp(0.0, sol.xs, sol.option["hedge"][g]) if g is not None else 0.0 for g in rows])
    vr = np.zeros((len(times), len(calls)))
    for k in range(len(calls)):
        sig = list(sol.lgm.sigma[:k])          # 앞 구간 그대로, k는 bump한 변동성에, 뒤 구간은 원래 시장 변동성에 다시 맞춘다
        for j in range(k, len(calls)):
            sig.append(_fit_sigma(hedge, m, sol.lgm.kappa, calls, sig, j, 1 + VEGA_BUMP if j == k else 1.0))
        lg = Lgm(sol.lgm.kappa, sol.lgm.knots, np.array(sig))
        oh, _, _ = _induct(hedge, m, lg, sol.xs, sol.grid, calls, idx, decide=True)
        bumped = np.array([np.interp(0.0, sol.xs, oh[g]) if g is not None else 0.0 for g in rows])
        vr[:, k] = np.where(times < calls[k] - 1e-9, (bumped - base) / VEGA_BUMP, 0.0)
    _VEGA_CACHE = {key: (calls, vr)}      # 한 번의 대입으로 바꿔 끼운다 (세션 스레드가 반쯤 지운 dict를 보지 않는다)
    return calls, vr

