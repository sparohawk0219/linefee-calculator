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
from simm import VERTICES

from .engine import leg_amounts_today, rate_kappas, trade_value_paths, trade_value_today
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


def _swaption_gap(trade: Trade, m: MarketData, kappa: float, times: np.ndarray, sig_before: list, k: int,
                  vol_factor: float = 1.0):
    """k번째 콜일 구간 sigma s의 함수: 모형 co-terminal ATM 스왑션 가격 - 시장(변동성 x vol_factor) 가격 (앞 구간 sigma는 고정)."""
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

    return price


SIG_LO, SIG_HI = 1e-6, 0.05     # 구간 sigma 탐색 범위


def _fit_sigma(trade: Trade, m: MarketData, kappa: float, times: np.ndarray, sig_before: list, k: int,
               vol_factor: float = 1.0) -> float:
    """k번째 콜일의 co-terminal ATM 스왑션(시장 변동성 x vol_factor)에 맞는 구간 sigma (앞 구간 sigma는 고정)."""
    price = _swaption_gap(trade, m, kappa, times, sig_before, k, vol_factor)
    lo, hi = SIG_LO, SIG_HI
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


def recalibrate(trade: Trade, m: MarketData, kappa: float, times: np.ndarray, guess: np.ndarray) -> Lgm:
    """calibrate와 같은 보정을 guess(bump 전 sigma) 근처에서 할선법으로 푼다 (커브 bump처럼 sigma가 조금만 바뀔 때).
    guess가 탐색 범위 끝이면 calibrate와 같은 이분법을 쓴다."""
    sig = []
    for k in range(len(times)):
        g0 = float(guess[k])
        if not SIG_LO < g0 < SIG_HI:
            sig.append(_fit_sigma(trade, m, kappa, times, sig, k))
            continue
        price = _swaption_gap(trade, m, kappa, times, sig, k)
        a, b = g0, g0 * (1 + 1e-4)
        fa, fb = price(a), price(b)
        for _ in range(6):
            if fb == fa or abs(b - a) < 1e-14:
                break
            a, fa, b = b, fb, b - fb * (b - a) / (fb - fa)
            fb = price(b)
        sig.append(b)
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
    xhat: np.ndarray       # (경로 x 시점) 경로 상태 x^ (헤지 기초 가치를 맞춘 x). 거래 만기 뒤 시점은 nan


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
    xhat_all = np.full((n_paths, n_t), np.nan)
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
        xhat_all[:, i] = xhat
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
    return PathResult(out, alive_all, vc, vh, call_prob, sol, xhat_all)


# ---------------------------------------------------------------------------
# SIMM 민감도 (VM+IM 상대의 IM, DECISIONS M35): 옵션을 포함한 가치 V(r+1bp) - V(r), V(sigma(1+h)) - V
# ---------------------------------------------------------------------------
VEGA_BUMP = 0.01     # 변동성 상대 1% (SIMM vega 위험 노출 = sigma x dV/dsigma ~ (V(sigma(1+h)) - V) / h)
DELTA_BUMP = 1e-4    # zero 금리 +1bp (SIMM 금리 delta)
POINT_TOL = 1e-8     # 한 점 bump가 같은 시점으로 보는 차이 (년)
SENS_CACHE_SIZE = 4  # 캐시에 남기는 입력 수 (딜러·고객 두 거래가 서로 밀어내지 않게)
_SENS_CACHE: dict = {}
# 경로별 IM 상태 사다리 (M36): 노드 t마다 x*(t) + z sqrt(zeta_t), z는 -IM_LADDER_SD ~ +IM_LADDER_SD 등간격 IM_LADDER_N점 (홀수, 가운데 z = 0)
IM_LADDER_N = 13
IM_LADDER_SD = 3.0


def ladder_z(n: int, half: float) -> np.ndarray:
    """사다리 점의 표준편차 배수 z_k = -half + 2 half k / (n - 1), k = 0..n-1. 가운데 점은 정확히 0이다 (n = 1이면 [0])."""
    if n % 2 != 1:
        raise ValueError(f"사다리 점 수는 홀수여야 합니다: {n}")
    if n == 1:
        return np.zeros(1)
    z = -half + 2 * half * np.arange(n) / (n - 1)
    z[n // 2] = 0.0
    return z


class _PointBump:
    """시점 s 한 점에서만 로그 할인계수를 -h 옮긴 커브 (다른 시점은 그대로)."""

    def __init__(self, base, s: float, h: float):
        self.base, self.s, self.h = base, s, h
        self.name = getattr(base, "name", "")

    def df(self, u):
        u = np.asarray(u, dtype=float)
        return self.base.df(u) * np.where(np.abs(u - self.s) < POINT_TOL, math.exp(-self.h), 1.0)


def _point_bumped(m: MarketData, ccy: str, s: float, h: float = DELTA_BUMP) -> MarketData:
    """ccy의 할인·추정·자국 담보 커브를 모두 시점 s 한 점에서 bump한 시장. 스왑션 정규 변동성은 그대로다
    (sigma는 이 커브에서 다시 맞춘다). 선도환율은 쓰지 않는다 (옵션 모형은 통화 단위)."""
    def bump(d):
        return {**d, ccy: _PointBump(d[ccy], s, h)} if ccy in d else d
    return replace(m, disc=bump(m.disc), proj=bump(m.proj), local=bump(m.local), _curve_cache={})


def forward_value(trade: Trade, m: MarketData, times: np.ndarray) -> np.ndarray:
    """오늘 커브의 선도로 본 시점별 기초 거래 가치 U_fwd(t) (통화 단위, 은행 기준, 지급일 > t).

    엔진과 같은 기준이다: 금액은 engine.leg_amounts_today(변동 다리는 추정 커브의 선도, 만기 원금 포함), 할인은 disc_for.
    t = 0이면 trade_value_today / 현물환율과 같다.
    """
    times = np.asarray(times, dtype=float)
    out = np.zeros(len(times))
    for leg in trade.legs:
        pay, amt = leg_amounts_today(leg, trade, m)
        disc = m.disc_for(leg)
        pv = amt * disc.df(pay)
        tail = np.append(np.cumsum(pv[::-1])[::-1], 0.0)            # tail[k] = sum_{i >= k} pv_i
        k = np.searchsorted(pay, times + 1e-9, side="right")       # 지급일 > t 인 첫 순번
        out += leg.sign * tail[k] / disc.df(times)
    return out


def _vertex_weights(tau: np.ndarray) -> np.ndarray:
    """(SIMM vertex x 남은 기간) 배분 가중치. simm.vertex_pv01과 같다 (vertex 사이 선형, 양끝 밖은 끝 vertex)."""
    w = np.zeros((len(VERTICES), len(tau)))
    for n, x in enumerate(tau):
        j = int(np.searchsorted(VERTICES, x))
        if j == 0:
            w[0, n] = 1.0
        elif j >= len(VERTICES):
            w[-1, n] = 1.0
        else:
            a = (VERTICES[j] - x) / (VERTICES[j] - VERTICES[j - 1])
            w[j - 1, n], w[j, n] = a, 1.0 - a
    return w


def _bump_points(trades, m: MarketData) -> np.ndarray:
    """옵션 모형이 커브를 읽는 시점 (지급일·시작일 > 0). 콜일은 콜 다리 지급일이다."""
    pts = [np.concatenate([m.schedule(tr, l).pay, m.schedule(tr, l).start]) for tr in trades for l in tr.legs]
    s = np.unique(np.round(np.concatenate(pts), 10))
    return s[s > POINT_TOL]


def _shifted_state(trade: Trade, m: MarketData, t: float, zeta_t: float, kappa: float, x0, dx: float, target):
    """모형(m, zeta_t)의 기초 가치 underlying(t, x) = target인 x. x0 근처에서 할선법 (기초 가치는 x에 단조).

    x0·target은 같은 길이의 배열(사다리 점)도 된다: 점마다 따로 푼 것과 같은 연산을 한 번에 한다. 스칼라를 주면 스칼라를 돌려준다.
    """
    scalar = np.ndim(x0) == 0
    x0 = np.atleast_1d(np.asarray(x0, dtype=float))
    target = np.broadcast_to(np.asarray(target, dtype=float), x0.shape)
    n = len(x0)
    f = underlying(trade, m, t, np.concatenate([x0, x0 + dx]), zeta_t, kappa, after=True) - np.concatenate([target, target])
    fa, fb = f[:n], f[n:]
    flat = fb == fa
    with np.errstate(divide="ignore", invalid="ignore"):
        x1 = np.where(flat, x0, x0 - fa * dx / (fb - fa))
        f1 = underlying(trade, m, t, x1, zeta_t, kappa, after=True) - target
        near = np.abs(x1 - x0) <= np.abs(x1 - x0 - dx)     # x1에 가까운 점과 한 번 더
        xa, fa2 = np.where(near, x0, x0 + dx), np.where(near, fa, fb)
        x2 = np.where(f1 == fa2, x1, x1 - f1 * (x1 - xa) / (f1 - fa2))
    out = np.where(flat, x0, x2)
    return float(out[0]) if scalar else out


@dataclass
class SimmSens:
    """콜러블 거래의 시점별 SIMM 민감도 (은행 기준, 통화 단위). regcap.im_profile·im_ladder가 받는다.

    delta·value·vega·xstar는 사다리 가운데 점 x*(t) 한 상태다 (M35, im_profile). ladder_*는 상태 사다리의 점별 값이다 (M36, 경로별 IM).
    가운데 점(ladder[:, N // 2])의 ladder_* 값은 delta·value·vega와 같다. 마지막 콜일 뒤·t = 0 노드는 모든 점이 가운데 점 값이다.
    """
    calls: np.ndarray            # 콜일
    delta: np.ndarray            # (시점 x SIMM vertex) 옵션 delta: zero 금리 vertex +1bp의 O 변화 (기초 delta는 regcap이 더한다)
    value: np.ndarray            # (시점) 콜러블 가치 V(t) = U_fwd(t) + O(t, x*(t)) (FX 민감도용)
    vega: np.ndarray | None      # (시점 x 콜일) vega 위험 노출, vega=False면 None
    xstar: np.ndarray            # (시점) 읽는 상태 x*(t)
    clipped: int                 # x*가 풀이 x 격자 밖이라 끝값에 붙은 노드 수
    z: np.ndarray                # (N) 사다리 점의 표준편차 배수 (가운데 0)
    ladder: np.ndarray           # (시점 x N) 사다리 상태 x_{t,k} = x*(t) + z_k sqrt(zeta_t) (헤지 LGM)
    ladder_delta: np.ndarray     # (시점 x N x SIMM vertex) 점별 옵션 delta
    ladder_value: np.ndarray     # (시점 x N) 점별 FX용 가치 U_fwd(t) + [u(t, x_k) - u(t, x*)] + O(t, x_k) (IM을 지는 거래)
    ladder_vega: np.ndarray | None   # (시점 x N x 콜일) 점별 vega 위험 노출
    lgm: Lgm                     # 상태 좌표의 LGM (deal_paths의 x^와 같은 모형)
    xs: np.ndarray               # 풀이 x 격자


def _sens_key(hedge: Trade, m: MarketData, p: BankParams, times: np.ndarray, client: Trade | None, vega: bool) -> str:
    """simm_sens 캐시 키: 거래, 평가일·출처, 그 통화 스왑션 격자 내용, 할인·추정 커브 노드 값, 풀이에 쓰는 kappa, 시점, 사다리 설정."""
    ccy = call_leg(hedge).ccy
    hsh = hashlib.sha1()
    g = m.swpt.get(ccy) or {}
    for k in ("exp", "ten", "vol"):
        hsh.update(np.asarray(g.get(k, []), float).tobytes())
    for tr in (hedge, client):
        for leg in (tr.legs if tr is not None else []):
            hsh.update(_curve_bytes(m.disc_for(leg)))
            if leg.kind == "float":
                hsh.update(_curve_bytes(m.proj[leg.ccy]))
    kappa = rate_kappas(m, [ccy], p, local=True)[ccy]
    return repr((hedge, client, bool(vega), m.source, m.as_of, hsh.hexdigest(), float(kappa),
                 tuple(np.round(times, 10)), int(IM_LADDER_N), float(IM_LADDER_SD)))


def simm_sens(hedge: Trade, m: MarketData, p: BankParams, times: np.ndarray, client: Trade | None = None,
              vega: bool = True) -> SimmSens:
    """콜러블 거래의 노드별 SIMM 민감도 (M35). client=None이면 헤지(딜러 콜 보유), 아니면 그 고객 거래(행사는 딜러 판단 hedge, 고정).

    노드 t의 가치 V(t) = U_fwd(t) + O(t, x*(t)). U_fwd는 엔진이 오늘 커브의 선도로 본 기초 가치(forward_value),
    x*(t)는 헤지 기초 가치 underlying(t, x)가 헤지 U_fwd(t)와 같아지는 상태다 (지급일 > t, deal_paths의 x^ 연결과 같은 방식, t = 0이면 0).
    민감도는 시장(또는 변동성)을 bump한 모형에서 다시 찾은 상태 x^_b(기초 가치 = bump한 시장의 U_fwd + 기준 상태의 기초 가치 - U_fwd,
    뒤 항은 x 격자 보간 잔차)에서 읽은 O와의 차이다. 같은 x에서 읽으면 sigma·zeta가 바뀐 만큼의 상태 이동이 민감도로 잡힌다 (L-097).

    금리 delta: 옵션 모형은 커브를 지급·시작일(기저 점)과 노드 시점에서만 읽는다. 기저 점마다 그 통화 커브 전부의 로그 할인계수를
    한 점 -1bp 옮겨 sigma를 다시 맞추고 딜러 행사를 다시 풀어(decide=True) 모든 노드의 O 변화를 한 번에 얻는다.
    노드 t의 vertex j bump(남은 기간 tau에 삼각 가중 zero +1bp, 로그 할인계수 -1bp x w_j(tau) x tau)는 기저 점 응답의 선형 결합이다.
    vega: 콜일 k의 co-terminal 스왑션 변동성만 상대 1% 올리고(k 이후 구간 sigma를 다시 맞춰 다른 스왑션 가격은 그대로) 딜러 행사를
    다시 푼다. SIMM IR vega는 만기(= 콜일 - t) vertex로 나눈다 (regcap.simm_im). 마지막 콜일 뒤 노드는 옵션이 없어 0이다.
    상태 사다리 (M36): 0 < t < 마지막 콜일 노드마다 x_{t,k} = x*(t) + z_k sqrt(zeta_t) (z: ladder_z(IM_LADDER_N, IM_LADDER_SD))에서
    같은 규칙으로 옵션 delta·vega·FX용 가치를 낸다. 점 x_k의 상태 잔차는 u(t, x_k) - U_fwd(t)이고, bump 모형의 상태는 기초 가치가
    bump한 U_fwd + 그 잔차인 점이다. 기저 점 풀이 횟수는 한 상태와 같고 상태 재탐색과 O 읽기만 점 수만큼이다.
    가운데 점은 x* 한 상태 계산을 그대로 쓴다 (M35 값과 비트 동일).
    같은 입력이면 다시 계산하지 않는다 (손익분기 반복에서 헤지는 그대로).
    """
    global _SENS_CACHE
    key = _sens_key(hedge, m, p, times, client, vega)
    hit = _SENS_CACHE.get(key)
    if hit is not None:
        return hit
    times = np.asarray(times, dtype=float)
    side = "hedge" if client is None else "client"
    sol = solve(hedge.mirrored() if client is None else client, hedge, m, p, times)
    k_, xs, grid, calls, idx = sol.lgm.kappa, sol.xs, sol.grid, sol.calls, sol.call_idx
    ccy = call_leg(hedge).ccy
    dx = float(xs[1] - xs[0])
    gi = {round(float(t), 10): i for i, t in enumerate(grid)}
    rows = [gi.get(round(float(t), 10)) for t in times]
    last = float(calls[-1]) if len(calls) else -np.inf
    live = np.array([g is not None and t < last - 1e-9 for t, g in zip(times, rows)], dtype=bool)
    zeta = sol.lgm.zeta(grid)
    opt = sol.option[side]
    u_fwd = forward_value(hedge, m, times)              # 상태를 정하는 기초 가치 (딜러 판단 거래)
    x0, gap, clipped = np.zeros(len(times)), np.zeros(len(times)), 0
    o0 = np.zeros(len(times))
    for i in np.flatnonzero(live):
        g = rows[i]
        if times[i] > 0:                                # t = 0은 zeta 0이라 x* = 0
            u = underlying(hedge, m, grid[g], xs, zeta[g], k_, after=True)
            order = np.argsort(u)
            us = u[order]
            x0[i] = np.interp(u_fwd[i], us, xs[order])
            clipped += int(u_fwd[i] < us[0] or u_fwd[i] > us[-1])
        gap[i] = float(underlying(hedge, m, grid[g], np.array([x0[i]]), zeta[g], k_, after=True)[0]) - u_fwd[i]
        o0[i] = np.interp(x0[i], xs, opt[g])
    fwd_tr = u_fwd if client is None else forward_value(client, m, times)    # IM을 지는 거래의 선도가치
    value = fwd_tr + o0

    # 상태 사다리 (M36): 가운데 점은 위의 x* 한 상태 계산 그대로 두고, 나머지 점(off)은 같은 규칙을 점 배열로 따로 계산한다.
    # 점 x_k의 상태 잔차 gap_k = u(t, x_k) - U_fwd(t), bump 모형의 상태는 기초 가치 = bump한 U_fwd + gap_k. t = 0은 zeta 0이라 한 상태다.
    z = ladder_z(IM_LADDER_N, IM_LADDER_SD)
    c = len(z) // 2
    zo = np.delete(z, c)
    lad = live & (times > 0) & (len(zo) > 0)
    tr = hedge if client is None else client
    xo, gap_o = np.repeat(x0[:, None], len(zo), axis=1), np.repeat(gap[:, None], len(zo), axis=1)
    o0_o, val_o = np.repeat(o0[:, None], len(zo), axis=1), np.repeat(value[:, None], len(zo), axis=1)
    for i in np.flatnonzero(lad):
        g = rows[i]
        xo[i] = x0[i] + zo * math.sqrt(zeta[g])
        gap_o[i] = underlying(hedge, m, grid[g], xo[i], zeta[g], k_, after=True) - u_fwd[i]
        o0_o[i] = np.interp(xo[i], xs, opt[g])
        ut = underlying(tr, m, grid[g], np.concatenate([[x0[i]], xo[i]]), zeta[g], k_, after=True)
        val_o[i] = fwd_tr[i] + (ut[1:] - ut[0]) + o0_o[i]

    def read(i, mb, lg_zeta, ob, target):
        """bump한 모형에서 다시 찾은 상태의 O - 기준 O."""
        g = rows[i]
        xb = _shifted_state(hedge, mb, grid[g], lg_zeta[g], k_, x0[i], dx, target)
        return np.interp(xb, xs, ob[g]) - o0[i]

    def read_off(i, mb, lg_zeta, ob, target):
        """read와 같은 규칙을 사다리의 나머지 점에 (점 배열)."""
        g = rows[i]
        xb = _shifted_state(hedge, mb, grid[g], lg_zeta[g], k_, xo[i], dx, target)
        return np.interp(xb, xs, ob[g]) - o0_o[i]

    def bumped_option(mb, lg):
        """bump한 모형의 O. 헤지는 딜러 행사를 다시 푼다. 고객 거래는 딜러 판단(bump 전 행사 영역)을 고정한다: 딜러에게 최적인 영역은
        헤지 가치에는 1차로 영향이 없지만(포락선) 라인피만큼 다른 고객 거래에는 영역 이동이 그대로 들어가고, x 격자 한 칸 단위로 뒤집혀 튄다."""
        if client is not None:
            return _induct(client, mb, lg, xs, grid, calls, idx, decide=False, exercise=sol.exercise)[0]
        return _induct(hedge, mb, lg, xs, grid, calls, idx, decide=True)[0]

    # 금리 delta: 기저 점 응답 dO[노드, 점] -> vertex 결합
    pts = _bump_points([hedge] + ([client] if client is not None else []), m)
    d_o = np.zeros((len(times), len(pts)))
    d_oo = np.zeros((len(times), len(zo), len(pts)))
    for b, s in enumerate(pts):
        nodes = np.flatnonzero(live & (times < s - POINT_TOL))
        if not len(nodes):
            continue
        mb = _point_bumped(m, ccy, float(s))
        lg = recalibrate(hedge, mb, k_, calls, sol.lgm.sigma)
        ob, zb = bumped_option(mb, lg), lg.zeta(grid)
        ub = forward_value(hedge, mb, times[nodes])
        for n, i in enumerate(nodes):
            d_o[i, b] = read(i, mb, zb, ob, ub[n] + gap[i])
            if lad[i]:
                d_oo[i, :, b] = read_off(i, mb, zb, ob, ub[n] + gap_o[i])
    delta = np.zeros((len(times), len(VERTICES)))
    for i in np.flatnonzero(live):
        tau = pts - times[i]
        use = tau > POINT_TOL
        delta[i] = _vertex_weights(tau[use]) @ (tau[use] * d_o[i, use])
    delta_o = np.repeat(delta[:, None, :], len(zo), axis=1)
    for i in np.flatnonzero(lad):
        tau = pts - times[i]
        use = tau > POINT_TOL
        delta_o[i] = (_vertex_weights(tau[use]) @ (tau[use][:, None] * d_oo[i][:, use].T)).T

    vr = vr_o = None
    if vega:
        vr = np.zeros((len(times), len(calls)))
        vr_o = np.zeros((len(times), len(zo), len(calls)))
        for k in range(len(calls)):
            sig = list(sol.lgm.sigma[:k])      # 앞 구간 그대로, k는 bump한 변동성에, 뒤 구간은 원래 시장 변동성에 다시 맞춘다
            for j in range(k, len(calls)):
                sig.append(_fit_sigma(hedge, m, k_, calls, sig, j, 1 + VEGA_BUMP if j == k else 1.0))
            lg = Lgm(k_, sol.lgm.knots, np.array(sig))
            ob, zb = bumped_option(m, lg), lg.zeta(grid)
            for i in np.flatnonzero(live & (times < calls[k] - 1e-9)):
                vr[i, k] = read(i, m, zb, ob, u_fwd[i] + gap[i]) / VEGA_BUMP
                if lad[i]:
                    vr_o[i, :, k] = read_off(i, m, zb, ob, u_fwd[i] + gap_o[i]) / VEGA_BUMP
        rest = ~lad                            # 사다리가 한 상태인 노드 (t = 0, 마지막 콜일 뒤): 모든 점이 가운데 점
        vr_o[rest] = vr[rest][:, None, :]

    def with_center(center, others):
        """(시점 x ...) 가운데 점 값과 (시점 x (N-1) x ...) 나머지 점 값을 (시점 x N x ...) 사다리 순서로."""
        return np.concatenate([others[:, :c], center[:, None], others[:, c:]], axis=1)

    out = SimmSens(calls, delta, value, vr, x0, clipped, z, with_center(x0, xo), with_center(delta, delta_o),
                   with_center(value, val_o), None if vr is None else with_center(vr, vr_o), sol.lgm, xs)
    keep = list(_SENS_CACHE.items())[-(SENS_CACHE_SIZE - 1):]
    _SENS_CACHE = dict(keep + [(key, out)])     # 한 번의 대입으로 바꿔 끼운다 (세션 스레드가 반쯤 지운 dict를 보지 않는다)
    return out


def _curve_bytes(c) -> bytes:
    """커브 노드 값 (Curve: 시점·로그 할인계수, ProductCurve: 구성 커브)."""
    if hasattr(c, "logdf"):
        return np.asarray(c.times, float).tobytes() + np.asarray(c.logdf, float).tobytes()
    return b"|".join(_curve_bytes(getattr(c, k)) for k in ("a", "b", "c"))


def vega_profile(hedge: Trade, m: MarketData, p: BankParams, times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(콜일, 시점 x 콜일 vega 위험 노출). 헤지 기준 simm_sens의 vega (같은 캐시)."""
    s = simm_sens(hedge, m, p, times)
    return s.calls, s.vega
