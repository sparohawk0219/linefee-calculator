"""비용 합산과 손익분기 계산.

비용 (모두 원화 현재가치, 시간 적분은 시뮬레이션 격자의 사다리꼴 규칙)
    E/L  = LGD x int EE(t) x D(t) x dS(t),  S(t) = (1 - PD)^t,  EE = E[max(V,0)] (무담보)
           VM 상대 (M40): EE = E[max(dV - NICA, 0)], dV = 마진 기간(vm_mpor_days, 기본 10영업일) 동안 가치 변화 ~ N(0, s^2)
           (engine.mpor_sd: 시점 상태의 금리·환율 민감도 x 시뮬레이션 변동성·상관), NICA = 받은 IM x (1 - IM 차감률)
    FVA  = s x int E[B(t)] x D(t) dt            (조달이익 인정 시: 해석적, 오늘 커브의 선도가치)
         = s x int (E[max(B,0)] - 0) x D dt     (불인정 시: 시뮬레이션)
           B(t) = 조달 필요액 = sum_{무담보·채권 VM 상대방} V_cp(t) - G(t)
           G(t) = 첫날 이익 중 아직 미수로 남은 부분 (자본으로 조달된 것으로 봄, KVA와 일관)
                = [V_고객(0) + V_헤지(0) + min(upfront, 0)] x 남은 비율(t)   (engine.remaining_value_ratio)
           s = 헤지 담보 통화의 조달 스프레드 (FTP - CSA 담보 이자)
           현금 VM 상대방은 담보 = 시가라 B에 들어가지 않는다. 채권 VM 상대방(M37)은 조달에서 무담보와 같다
             (받은 채권은 소유권 이전이 없어 레포 조달에 못 쓰고, 낸 채권은 비용 0, 헤지 딜러 현금 VM은 그대로).
             신용(SA-CCR·CVA, E/L은 현금 VM과 같은 MPOR 손실)은 담보로 인정한다. 거래일 기준으로
             BTB 헤지(오프마켓):   B(0) = 딜러에 낸 VM
             시장가 헤지:          B(0) = 0
           받은 upfront 현금은 자본(첫날 이익)이며 조달을 대체하는 효과는 KVA에서만 반영한다.
    MVA  = int IM_냄(t) x IM 조달 스프레드 x D dt
    KVA  = int [(h - r(t)) x E[K(t)] + (r(t) - r_d(t)) x E[min(G(t)+, K(t))]] x e^{-ht} dt
           h = 세전 요구수익률, r(t) = KRW 조달 기준금리(원화 IRS 커브) 선도 + KVA 조달 스프레드(KRW FTP - CD 커브).
           첫날 이익을 CET1로 적립하고, 묶인 자본이 조달을 대체한다 (확정 방식, M1).
           다만 자본 중 미수(running 라인피의 첫날 이익 G)에 묶인 부분 min(G, K)는 현금이 아니라 r을 벌지 못하고
           미수의 할인 이자 r_d(engine.receivable_df)만 번다 (M1 보완, Run C L-076). 항목 "KVA (미수에 묶인 자본)".
    KVA (운영위험) = int (h - r(t)) x K_op(t) x e^{-ht} dt,  K_op = CET1 목표비율 x 12.5 x BIC x ILM x max(D, 0) / N  (0 <= t < N년)
           신 표준방법 근사 (M28): 첫날 이익 D가 영업지수 BI의 금융 요소에 N(=3)년 평균으로 들어가 BI를 N년 동안 D/N 올린다.
    처리 비용 = 건당 처리·관리 비용 (원, 상수)
    Mutual Break (M38): N년 이후 첫 지급일 t_b에 시장가로 정산(무조건 실행). 고객 쪽 조항이면(고객·둘 다) 남은 헤지도 해지해
           고객·헤지의 가치·EAD·IM이 t_b 이후 0이 된다. 자본은 t_b 전에도 원래 만기 기준(break 불인정). 첫날 이익은 그대로
           (정산가에 남은 수수료 가치가 들어 있다), 수수료가 붙은 거래가 정산되면 미수 G도 t_b에 0. 한쪽만이면
           해지·재헤지 비용 = 연 bp x 원화 명목 x int_{t_b}^{T} D dt. 헤지 쪽만이면 재헤지가 같은 조건으로 이어진다고 근사.
첫날 이익 = V_고객(0) + V_헤지(0) + upfront
순마진   = 첫날 이익 - 비용 합계
몬테카를로 표준오차: 순마진을 경로별 기여의 평균으로 쓰고(대조 난수면 짝 평균) 표준편차 / sqrt(경로 수).
"""
from dataclasses import dataclass, field, replace

import numpy as np

from .engine import (accreted_factor, gap_exposure, leg_annuity_krw, leg_value_today, mpor_sd, nd_scale, receivable_df,
                     remaining_value_ratio, simulate,
                     trade_forward_value, trade_value_paths, trade_value_today)
from .market import MarketData
from simm import PARAMS as SIMM_PARAMS

from . import callable as cl
from .regcap import capital_paths, ccp_im_profile, im_profile, path_im, path_mean, sa_ccr_ead
from .trade import (BankParams, Counterparty, Deal, Trade, collateralised, exponential, price_leg, untradable,
                    vm_haircut)


def fx_unit_pv(tr: Trade, m: MarketData) -> float:
    """FX 선도 조정 단위(가격 통화 1단위 / 기준 통화 1단위)의 원화 현재가치 = 기준 통화 명목 x 가격 통화 만기 금액 1단위 가치.

    가격 통화 다리: KRW(원/외화), 없으면 USD가 아닌 다리 (USDBRL NDF: 헤알/달러). ND는 고정일~결제일 배수(nd_scale)를 곱한다.
    """
    k = price_leg(tr)
    leg, base = tr.legs[k], tr.legs[1 - k]
    return base.notional * float(m.disc_for(leg).df(m.end_time(tr)) * m.spot[leg.ccy] * nd_scale(leg, tr, m)[-1])


def market_hedge(client_trade: Trade, m: MarketData, dealer: Counterparty | None = None,
                 p: BankParams | None = None) -> Trade:
    """딜러 라인·CCP 헤지: 고객 거래의 반대 포지션을 시장가(거래일 가치 0)로 체결한다.

    dealer를 주면 그 상대방의 담보 통화 커브로 평가한 시장가다 (collateralised, M24. KRW CSA 딜러면 CD 커브 할인).

    통화스왑: 미러 거래의 은행 지급 다리 금리(변동이면 스프레드)를 바꿔 가치 0으로 맞춘다.
    IRS·OIS (CCP 헤지): 미러 거래의 고정금리 다리 금리를 바꿔 가치 0으로 맞춘다.
    FX 선도: 미러 거래의 가격 통화 다리(KRW, 없으면 USD가 아닌 다리) 금액(= 선도환율)을 바꿔 가치 0으로 맞춘다.
    BUS/252(지수 복리) 다리는 금리에 비선형이라 뉴턴 반복으로 맞춘다.
    콜러블(M31): 미러(예금은 같은 쿠폰의 콜러블 스왑)의 고정·제로 금리를 콜 반영 가치 0으로 맞춘다 (callable.par_hedge).
    """
    if client_trade.call is not None:
        return cl.par_hedge(client_trade, m, p or BankParams(), dealer)
    hedge = collateralised(client_trade.mirrored(), dealer)
    if client_trade.product == "FXFWD":
        idx = price_leg(hedge)
        leg = hedge.legs[idx]
        v_leg = leg_value_today(leg, hedge, m)
        v_other = trade_value_today(hedge, m) - v_leg
        legs = list(hedge.legs)
        legs[idx] = replace(leg, notional=leg.notional * (-v_other / v_leg))
        return replace(hedge, legs=legs)
    if client_trade.product == "IRS":
        idx = next(i for i, l in enumerate(hedge.legs) if l.kind in ("fixed", "zero"))
    else:
        idx = hedge.leg("pay")
    leg = hedge.legs[idx]
    v0 = trade_value_today(hedge, m)
    out = hedge.bumped(idx, -v0 / (leg.sign * leg_annuity_krw(leg, hedge, m)))
    if exponential(leg):
        for _ in range(20):
            v, lg = trade_value_today(out, m), out.legs[idx]
            if abs(v) < 1e-3:   # 원
                break
            out = out.bumped(idx, -v / (lg.sign * leg_annuity_krw(lg, out, m)))
    return out


def par_client(client_trade: Trade, m: MarketData) -> Trade:
    """고객 거래를 시장가로: 은행 수취 다리 금리(변동이면 스프레드, FX 선도는 KRW 금액)를 조정해 가치 0.

    IRS·OIS는 고정금리 다리를 조정한다.
    """
    if client_trade.call is not None and client_trade.form == "deposit":
        h = market_hedge(client_trade, m)
        rate = next(l for l in h.legs if l.kind in ("fixed", "zero")).rate
        return replace(client_trade, legs=[replace(client_trade.legs[0], rate=rate)])
    return market_hedge(client_trade, m).mirrored()


def market_gap(client_trade: Trade, m: MarketData, p: BankParams | None = None) -> float:
    """고객 거래(라인피 전)의 시장가 대비 차이, Trade.favoured 단위 (통화스왑·IRS: 연 소수, FX: 원/외화 1단위).

    양수 = 은행에 유리(이미 라인피처럼 받는 오프마켓). 콜러블은 콜 반영 가치 / 콜 반영 조정 단위 가치이고,
    옵션 모형은 run과 같은 파라미터 p로 푼다 (None이면 기본값. L-111).
    """
    if client_trade.call is not None:
        p = p or BankParams()
        return cl.client_value_today(client_trade, m, p) / cl.unit_value(client_trade, "client", m, p)
    v0 = trade_value_today(client_trade, m)
    if client_trade.product == "IRS":
        idx = next(i for i, l in enumerate(client_trade.legs) if l.kind in ("fixed", "zero"))
        leg = client_trade.legs[idx]
        return v0 / leg_annuity_krw(leg, client_trade, m)
    if client_trade.product == "FXFWD":
        return v0 / fx_unit_pv(client_trade, m)
    leg = client_trade.legs[client_trade.leg("receive")]
    return v0 / leg_annuity_krw(leg, client_trade, m)


# ---------------------------------------------------------------------------
# 적분 가중치 (사다리꼴)
# ---------------------------------------------------------------------------
def _trap(times: np.ndarray) -> np.ndarray:
    dt = np.diff(times)
    w = np.zeros_like(times)
    w[:-1] += dt / 2
    w[1:] += dt / 2
    return w


def _kva_weights(times: np.ndarray, h: float, r: np.ndarray) -> np.ndarray:
    """KVA = sum_j w_j K(t_j). 구간 i의 (h - r_i) dt_i를 양 끝 노드에 반씩, 노드마다 e^{-h t_j}."""
    a = (h - r) * np.diff(times) / 2
    w = np.zeros_like(times)
    w[:-1] += a
    w[1:] += a
    return w * np.exp(-h * times)


def _spread_weights(times: np.ndarray, h: float, s: np.ndarray) -> np.ndarray:
    """sum_j w_j X(t_j) = int s(t) X(t) e^{-ht} dt (사다리꼴). 구간 i의 s_i dt_i를 양 끝 노드에 반씩."""
    a = s * np.diff(times) / 2
    w = np.zeros_like(times)
    w[:-1] += a
    w[1:] += a
    return w * np.exp(-h * times)


def _el_weights(times: np.ndarray, disc: np.ndarray, pd: float, lgd: float) -> np.ndarray:
    surv = (1 - pd) ** times
    ds = (surv[:-1] - surv[1:]) / 2
    w = np.zeros_like(times)
    w[:-1] += ds
    w[1:] += ds
    return lgd * disc * w


def _pair_mean(x: np.ndarray, antithetic: bool) -> np.ndarray:
    if not antithetic:
        return x
    h = len(x) // 2
    return (x[:h] + x[h:2 * h]) / 2


@dataclass
class Run:
    times: np.ndarray
    day1: float                      # 첫날 이익 (원)
    v0_client: float
    v0_hedge: float
    costs: dict                      # 항목 -> 원 (양수 = 비용)
    capital: dict                    # "고객 신용" 등 -> 시점별 기대 필요자본 (원)
    rwa: dict                        # 같은 키 -> 시점별 기대 RWA
    ee_client: np.ndarray
    pfe_client: np.ndarray           # 95%
    vm_posted: np.ndarray            # 딜러 등 현금 VM 상대방에 낸 VM 기대값 (표시용. 채권 VM은 넣지 않음)
    vm_received: np.ndarray
    fund_need: np.ndarray            # E[max(B,0)] 조달 필요액 (시뮬레이션)
    fund_surplus: np.ndarray         # E[max(-B,0)] 조달 여유 (시뮬레이션)
    fund_expected: np.ndarray        # E[B] 해석적 (오늘 커브 선도가치)
    im: np.ndarray                   # 헤지 상대방에 낸 IM
    funding_rate: np.ndarray         # r(t), 구간 [t, t+dt]
    ftp: float                       # FVA에 쓴 담보 조달 스프레드
    disc: np.ndarray                 # D(t)
    net_se: float = 0.0              # 순마진 몬테카를로 표준오차 (원)
    mc_check: tuple | None = None    # 음수 평균회귀일 때만: (경로 평균이 선도가치와 3 표준오차 넘게 다른 시점 수, 시점 수). L-034
    kappa: dict | None = None                  # 통화별 금리 평균회귀 kappa (engine.rate_kappas)
    tied_capital: np.ndarray | None = None     # E[min(G(t)+, K(t))] 미수에 묶인 자본 (원). L-076
    op_times: np.ndarray | None = None         # 운영위험 자본 격자 (년, 0 ~ N년). L-090
    op_capital: np.ndarray | None = None       # 운영위험 필요자본 (원)
    op_rate: np.ndarray | None = None          # 그 격자의 KVA 조달금리 r(t)
    receivable_rate: np.ndarray | None = None  # r_d(t) 미수의 할인 이자율, 구간 [t, t+dt]
    ee: dict | None = None                     # "고객"·"딜러" -> 시점별 E[max(V, 0)] (원, 담보 전). 은행 관리회계 E/L 비교용 (bank_el)
    alive: np.ndarray | None = None            # 콜러블: 시점별 콜 전 비율 (시뮬레이션 측도). 콜 없는 거래는 None
    call: dict | None = None                   # 콜러블: {"times": 콜일, "prob": 누적 콜 확률, "sigma": 보정 sigma, "kappa": kappa}
    mutual_break: dict | None = None           # Mutual Break (M38): {"at": N, "side": 조항 거래, "time": 정산 시점 t_b}
    params: BankParams = field(repr=False, default=None)

    def _sum(self, prefix: str) -> float:
        return float(sum(v for k, v in self.costs.items() if k.startswith(prefix)))

    @property
    def el(self) -> float:
        return self._sum("E/L")

    @property
    def funding(self) -> float:
        """FVA + MVA (기간 손익으로 실제 발생하는 조달비용)."""
        return self._sum("FVA") + self._sum("MVA")

    @property
    def kva(self) -> float:
        return self._sum("KVA")

    @property
    def accounting_net(self) -> float:
        """회계 손익: 첫날 이익 - E/L (내부 위험조정영업수익 기준)."""
        return self.day1 - self.el

    @property
    def funded_net(self) -> float:
        """조달비용 반영 손익: 회계 손익 - FVA - MVA (현재가치)."""
        return self.accounting_net - self.funding

    @property
    def total_cost(self) -> float:
        return float(sum(self.costs.values()))

    @property
    def net(self) -> float:
        return self.day1 - self.total_cost

    @property
    def total_capital(self) -> np.ndarray:
        return sum(self.capital.values())

    def kva_at(self, hurdle_after_tax: float) -> float:
        h = hurdle_after_tax / (1 - self.params.tax_rate)
        out = float(_kva_weights(self.times, h, self.funding_rate) @ self.total_capital)
        if self.tied_capital is not None:
            out += float(_spread_weights(self.times, h, self.funding_rate - self.receivable_rate) @ self.tied_capital)
        if self.op_capital is not None:
            out += float(_kva_weights(self.op_times, h, self.op_rate) @ self.op_capital)
        return out

    def net_at(self, hurdle_after_tax: float) -> float:
        kva_items = [k for k in self.costs if k.startswith("KVA")]
        other = self.total_cost - sum(self.costs[k] for k in kva_items)
        return self.day1 - other - self.kva_at(hurdle_after_tax)

    def breakeven_hurdle(self, upper: float = 0.5) -> float | None:
        """순마진이 처음 0이 되는 세후 요구수익률. 0%에서도 손실이면 None, upper까지 이익이면 upper.

        KVA = int (h - r) K e^{-ht} dt 는 h에 단조가 아니다 (h가 아주 크면 e^{-ht} 때문에 다시 작아짐).
        그래서 0%부터 0.1%p 간격으로 올라가며 첫 부호 변화를 찾고 그 구간에서 이분법을 쓴다.
        """
        if self.net_at(0.0) < 0:
            return None
        grid = np.arange(0.0, upper + 1e-9, 0.001)
        prev = 0.0
        for h in grid[1:]:
            if self.net_at(h) < 0:
                lo, hi = prev, h
                for _ in range(40):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if self.net_at(mid) > 0 else (lo, mid)
                return (lo + hi) / 2
            prev = h
        return upper

    def worst_net(self, upper: float = 0.5) -> tuple[float, float]:
        """세후 요구수익률 0 ~ upper에서 가장 낮은 순마진과 그때의 요구수익률."""
        grid = np.arange(0.0, upper + 1e-9, 0.005)
        vals = [self.net_at(h) for h in grid]
        i = int(np.argmin(vals))
        return float(vals[i]), float(grid[i])


def _op_risk_capital(day1: float, p: BankParams, fund_curve) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(시점, 운영위험 필요자본, 구간 조달금리 r). 신 표준방법 근사 (M28, Run C L-090).

    BI의 금융 요소는 트레이딩 손익의 N년 평균이므로 첫날 이익 D는 N년 동안 BI를 D/N 올린다 (D < 0이면 0으로 본다).
    추가 운영위험 자본 = BIC(한계 구간 계수) x ILM x D/N, 필요 CET1 = 목표비율 x 12.5 x 그 자본. 0 <= t < N에서 상수.
    """
    n = max(int(p.op_risk_years), 1)
    t = np.linspace(0.0, float(n), 52 * n + 1)
    k = p.capital_ratio * 12.5 * p.op_risk_bic * p.op_risk_ilm * max(day1, 0.0) / n
    cap = np.full_like(t, k)     # [0, N] 구간 상수 (사다리꼴이 int_0^N을 그대로 적분)
    r = -np.diff(np.log(fund_curve.df(t))) / np.diff(t) + p.kva_funding_spread
    return t, cap, r


def mc_martingale_check(values: np.ndarray, forward: np.ndarray, antithetic: bool) -> tuple[int, int]:
    """경로 평균 시가가 오늘 커브의 선도가치와 맞는지 (3 표준오차 초과 시점 수, 시점 수 - 1). 진단값이며 계산에 쓰지 않는다.

    음수 평균회귀가 크면 할인계수가 소수 경로의 극단값에 몰려 평균이 선도가치에서 벗어난다 (표준오차는 작게 나온다).
    """
    v = (values[: len(values) // 2] + values[len(values) // 2:]) / 2 if antithetic else values
    se = v.std(axis=0, ddof=1) / np.sqrt(len(v))
    z = np.abs(values.mean(axis=0) - forward) / np.maximum(se, 1.0)
    return int((z[1:] > 3).sum()), len(z) - 1


class UntradableError(ValueError):
    """거래불가 상대방 (부도 등급, DECISIONS M25)."""


BREAK_TOL = 0.05   # N년 지급일 찾기 허용 (년, 약 18일): 시작일 지연(T+2)·휴일 조정으로 지급일이 N년보다 조금 늦다


def break_time(deal: Deal, m: MarketData) -> float:
    """Mutual Break 정산 시점 t_b (년, 평가일 기준): 조항이 붙은 거래의 지급일 중 N년 - 허용 이후 첫 날 (M38).
    지급일이 없으면(FX 선도) N년. 만기 전이 아니면 ValueError."""
    mb = deal.mutual_break
    tr = deal.client_trade if mb.on_client else deal.hedge_trade
    if not mb.at < tr.maturity - 1e-9:
        raise ValueError(f"Mutual Break 시점 {mb.at:g}년이 만기({tr.maturity:g}년) 전이 아닙니다")
    pays = np.concatenate([m.schedule(tr, l).pay for l in tr.legs])
    end = m.end_time(tr)
    cand = pays[(pays >= mb.at - BREAK_TOL) & (pays < end - 1e-9)]
    tb = float(cand.min()) if cand.size else float(mb.at)
    if not tb < end - 1e-6:
        raise ValueError(f"Mutual Break 시점 {mb.at:g}년이 만기({tr.maturity:g}년) 전이 아닙니다")
    return tb


def break_mask(times: np.ndarray, tb: float) -> np.ndarray:
    """t_b까지 살아 있는 비율 (격자 노드별). 노드 j의 칸 [t_j - dt/2, t_j + dt/2] 중 t_b 앞 부분의 비율.
    같은 간격 격자에서 사다리꼴 가중치와 곱하면 상수의 적분이 int_0^{t_b}와 정확히 같다 (t_b가 격자 사이여도 연속)."""
    dt = times[1] - times[0]
    return np.clip((tb - times) / dt + 0.5, 0.0, 1.0)


def _break_cost(deal: Deal, m: MarketData, p: BankParams, tb: float) -> float:
    """한쪽만 정산될 때 남는 헤지의 해지(고객 쪽) 또는 재헤지(헤지 쪽) 비용 (원). 연 bp x 원화 명목 x int_{t_b}^{T} D_KRW dt."""
    tr = deal.hedge_trade
    notional = max(abs(l.notional) * (1.0 if l.ccy == "KRW" else float(m.spot[l.ccy])) for l in tr.legs)
    t = np.linspace(tb, m.end_time(tr), 201)
    ann = float(m.disc["KRW"].df(t) @ _trap(t))
    return p.break_cost_bp / 1e4 * notional * ann


def run(deal: Deal, m: MarketData, p: BankParams) -> Run:
    for cp in (deal.client, deal.dealer):
        if (why := untradable(cp)) is not None:
            raise UntradableError(why)
    ccys = set(deal.client_trade.calendar_ccys) | set(deal.hedge_trade.calendar_ccys)   # ND는 USD 포함 (M42)
    ends = {id(tr): m.end_time(tr) for tr in (deal.client_trade, deal.hedge_trade)}
    horizon = max(ends.values())
    # 같은 통화 IRS·OIS 거래(고객·헤지 모두)면 KRW 금리 변동성을 KRW IRS 10년물 추정치로 (engine.factor_setup local)
    local = all(tr.product == "IRS" for tr in (deal.client_trade, deal.hedge_trade))
    s = simulate(m, ccys, horizon, p, local=local)
    times = s.times
    dt = np.diff(times)
    disc = m.disc["KRW"].df(times)
    trap = _trap(times)
    fund_curve = m.local.get("KRW", m.disc["KRW"]) if p.kva_funding == "krw_irs" else m.disc["KRW"]
    fdf = fund_curve.df(times)
    r = -np.diff(np.log(fdf)) / dt + p.kva_funding_spread
    h = p.cost_of_capital
    w_kva = _kva_weights(times, h, r)

    parties = [("고객", deal.client, deal.client_trade), ("딜러", deal.dealer, deal.hedge_trade)]
    callable_deal = deal.hedge_trade.call is not None
    mb = deal.mutual_break
    if mb is not None and (callable_deal or deal.client_trade.call is not None or deal.client_trade.form == "deposit"):
        raise ValueError("Mutual Break는 콜러블·예금과 함께 쓸 수 없습니다")
    tb = break_time(deal, m) if mb is not None else None
    settle = break_mask(times, tb) if mb is not None else None
    am = settle if mb is not None and mb.on_client else None   # 고객 정산이면 헤지도 해지: 둘 다 t_b 뒤 0
    if callable_deal:   # 콜러블 (M31): 딜러 최적 콜, 고객 동시 콜. 콜된 경로는 그 뒤 가치·EAD 0
        cp_res = cl.deal_paths(deal.client_trade, deal.hedge_trade, m, s, p)
        values, alive_paths = cp_res.values, cp_res.alive
    else:
        values = {name: trade_value_paths(tr, m, s) for name, _, tr in parties}
        alive_paths = None
    raw_values = values
    if am is not None:   # Mutual Break (M38): 정산 뒤 가치 0 (EAD는 정산 전 가치로 계산하고 비율을 곱한다)
        values = {k: v * am[None, :] for k, v in values.items()}
    n_paths = values["고객"].shape[0]

    def _fwd(tr):
        f = trade_forward_value(tr, m, times)
        return f * am if am is not None else f

    costs, capital, rwa = {}, {}, {}
    path_cost = np.zeros(n_paths)          # 경로별 비용 합 (표준오차용)
    cap_total = np.zeros_like(values["고객"])   # 경로별 필요자본 합 (미수에 묶인 자본 min(G, K)용)
    vm_net = np.zeros_like(values["고객"])
    unc = np.zeros_like(values["고객"])
    unc_fwd = np.zeros_like(times)
    im_dealer = np.zeros_like(times)
    for name, cp, tr in parties:
        v = values[name]
        end = ends[id(tr)]
        if cp.csa.ccp:      # 은행이 CCP에 일방 납부, 받는 IM 없음
            ccy = tr.legs[0].ccy
            im_post = ccp_im_profile(tr, times, m, s.rate_vol[ccy], p.ccp_im_mpor_days, p.ccp_im_conf)
            im_recv = np.zeros_like(times)
        elif cp.csa.vm and cp.csa.im:   # 양방향 SIMM, 같은 금액. 콜러블 스왑은 옵션 포함 민감도 (M35, vega·곡률은 위험가중치가 있을 때)
            if callable_deal and tr.form != "deposit":   # 경로별 IM (M36): (경로 x 시점), 콜된 경로는 0
                sens = cl.simm_sens(deal.hedge_trade, m, p, times, client=None if name == "딜러" else tr,
                                    vega=SIMM_PARAMS[p.simm_version].get("rw_vega") is not None)
                im_post = im_recv = path_im(tr, times, m, p.simm_version, sens, cp_res.xhat, alive_paths)
            else:
                im_post = im_recv = im_profile(tr, times, m, p.simm_version)
        else:
            im_post = im_recv = np.zeros_like(times)
        im_ead = im_recv
        if am is not None:
            im_post, im_recv = im_post * am, im_recv * am
        if name == "딜러":
            im_dealer = path_mean(im_post) if im_post.ndim == 2 else im_post   # 화면 IM: 경로 평균 (콜된 경로 0 포함)
        if tr.form == "deposit":   # 예금은 파생이 아니다: 고객 신용·CVA 자본, E/L 없음. 조달(B)에는 들어간다 (M33)
            unc += v
            unc_fwd += v.mean(axis=0)
            continue
        nf = accreted_factor(tr, m, times, average=True) if any(l.kind == "zero" for l in tr.legs) else None
        # 만기 end는 원래 만기 (Mutual Break 불인정, M38): 정산 전에도 SA-CCR·BA-CVA 만기를 줄이지 않는다
        ead = sa_ccr_ead(raw_values[name], tr, times, s.fx, cp.csa, im_ead, end, nf, vm_haircut=vm_haircut(cp.csa, p))
        if alive_paths is not None:
            ead = ead * alive_paths
        if am is not None:
            ead = ead * am[None, :]
        cap = capital_paths(ead, cp, times, p, end)
        for kind, key in (("신용", "ccr"), ("CVA", "cva")):
            label = f"{name} {kind}"
            capital[label] = cap[key].mean(axis=0)
            rwa[label] = cap[f"rwa_{key}"].mean(axis=0)
            kva_path = cap[key] @ w_kva
            costs[f"KVA ({label})"] = float(kva_path.mean())
            path_cost += kva_path
            cap_total = cap_total + cap[key]
        if cp.csa.vm:
            if cp.csa.vm_collateral == "bond":   # 채권 VM (M37): 조달은 무담보와 같다 (받은 채권은 레포 조달 불가)
                unc += v
                unc_fwd += v.mean(axis=0) if callable_deal else _fwd(tr)
            else:                                # 현금 VM: 담보 = 시가라 조달 필요액에 들어가지 않는다
                vm_net += -v
            if cp.pd > 0 and p.vm_mpor_days > 0:
                # VM 상대의 MPOR 손실 (M40): 부도 뒤 정산까지 vm_mpor_days영업일 동안 오른 가치(받은 IM 초과분)를 잃는다
                sdv = mpor_sd(tr, m, s, p.vm_mpor_days / 250)
                sdv = sdv * ((end - times) > 1e-9)[None, :]      # 마지막 지급 시점: 남은 거래 없음 (SA-CCR add-on과 같다)
                if alive_paths is not None:   # 콜러블: 기초 스왑 민감도 x 살아 있는 경로 (옵션 delta 미반영, 근사)
                    sdv = sdv * alive_paths
                if am is not None:
                    sdv = sdv * am[None, :]
                nica = im_recv * (1 - cp.csa.im_haircut) if cp.csa.im and not cp.csa.ccp else 0.0
                el_path = gap_exposure(sdv, nica) @ _el_weights(times, disc, cp.pd, cp.lgd)
                costs[f"E/L ({name})"] = float(el_path.mean())
                path_cost += el_path
            if im_post.ndim == 2:   # 경로별 IM (M36): 경로별 MVA, 비용은 경로 평균
                mva_path = im_post * p.im_funding_spread * disc[None, :] @ trap
                costs[f"MVA ({name} IM)"] = float(mva_path.mean())
                path_cost += mva_path
            else:
                mva = float(im_post * p.im_funding_spread * disc @ trap)
                costs[f"MVA ({name} IM)"] = mva
                path_cost += mva
        else:
            unc += v
            unc_fwd += v.mean(axis=0) if callable_deal else _fwd(tr)
            el_path = np.maximum(v, 0) @ _el_weights(times, disc, cp.pd, cp.lgd)
            costs[f"E/L ({name})"] = float(el_path.mean())
            path_cost += el_path

    if callable_deal:
        v0c, v0h = cp_res.v0_client, cp_res.v0_hedge
    else:
        v0c = trade_value_today(deal.client_trade, m)
        v0h = trade_value_today(deal.hedge_trade, m)
    side, idx = _solve_leg(deal)
    tr = deal.hedge_trade if side == "hedge" else deal.client_trade
    g = (v0c + v0h + min(deal.upfront_krw, 0.0)) * remaining_value_ratio(tr.legs[idx], tr, m, times)
    if alive_paths is not None:   # 콜되면 남은 라인피도 사라진다 (기대값 근사)
        g = g * alive_paths.mean(axis=0)
    if mb is not None and (mb.on_hedge if side == "hedge" else mb.on_client):   # 수수료가 붙은 거래가 정산되면 남은 수수료를 그때 받는다
        g = g * settle
    # 미수에 묶인 자본: K 중 min(G, K)는 r 대신 미수의 할인 이자 r_d만 번다 -> (r - r_d) x min(G, K)를 KVA에 더한다 (L-076)
    r_d = -np.diff(np.log(receivable_df(tr.legs[idx], tr, m, times))) / dt
    tied = np.minimum(np.maximum(g, 0.0)[None, :], cap_total)
    tied_path = tied @ _spread_weights(times, h, r - r_d)
    costs["KVA (미수에 묶인 자본)"] = float(tied_path.mean())
    path_cost += tied_path
    b = unc - g[None, :]
    need = np.maximum(b, 0).mean(axis=0)
    surplus = np.maximum(-b, 0).mean(axis=0)
    expected_b = unc_fwd - g
    sp = p.ftp_for(deal.dealer.csa.ccy)   # 헤지 담보 통화의 조달 스프레드
    wd = disc * trap * sp
    if p.recognise_fba:    # 대칭 스프레드: FVA = s x int E[B] D dt, 선형이라 해석적으로
        fva = float(expected_b @ wd)
        if callable_deal:   # 콜러블의 E[B]는 경로 평균이다: 경로별 FVA를 비용에 넣어 표준오차에 반영 (L-112)
            path_cost += (unc - g[None, :]) @ wd
        else:
            path_cost += fva
    else:
        fva_path = np.maximum(b, 0) @ wd
        fva = float(fva_path.mean())
        path_cost += fva_path
    costs["FVA (조달)"] = fva

    day1 = v0c + v0h + deal.upfront_krw
    # 운영위험 자본 (M28, L-090): 첫날 이익이 BI를 N년 동안 D/N 올린다. 결정적이라 자체 격자(주 단위)로 적분한다
    op_t, op_k, op_r = _op_risk_capital(day1, p, fund_curve)
    costs["KVA (운영위험)"] = float(_kva_weights(op_t, h, op_r) @ op_k)
    path_cost += costs["KVA (운영위험)"]
    if p.processing_cost_krw:
        costs["처리 비용"] = float(p.processing_cost_krw)
        path_cost += costs["처리 비용"]
    if mb is not None and mb.side != "both" and p.break_cost_bp:
        label = "Mutual Break (헤지 해지)" if mb.side == "client" else "Mutual Break (재헤지)"
        costs[label] = _break_cost(deal, m, p, tb)
        path_cost += costs[label]
    net_path = _pair_mean(day1 - path_cost, p.antithetic)
    client_v = values["고객"]
    mc_check = None
    if min(s.kappa.values()) < 0 and not callable_deal:   # 음수 평균회귀(M14 허용 범위)일 때만 시뮬레이션 수렴을 점검한다
        checks = [mc_martingale_check(raw_values[name], trade_forward_value(tr, m, times), p.antithetic)
                  for name, _, tr in parties]
        mc_check = max(checks, key=lambda c: c[0] / max(c[1], 1))
    return Run(
        times=times, day1=day1, v0_client=v0c, v0_hedge=v0h,
        costs={k: v for k, v in costs.items() if abs(v) > 0 or k.startswith(("FVA", "KVA"))},
        capital=capital, rwa=rwa,
        ee_client=np.maximum(client_v, 0).mean(axis=0),
        pfe_client=np.quantile(np.maximum(client_v, 0), 0.95, axis=0),
        vm_posted=np.maximum(vm_net, 0).mean(axis=0), vm_received=np.maximum(-vm_net, 0).mean(axis=0),
        fund_need=need, fund_surplus=surplus, fund_expected=expected_b, im=im_dealer, ftp=sp,
        funding_rate=r, disc=disc, net_se=float(net_path.std(ddof=1) / np.sqrt(len(net_path))), params=p, mc_check=mc_check,
        ee={name: np.maximum(values[name], 0).mean(axis=0) for name, _, _ in parties},
        alive=alive_paths.mean(axis=0) if alive_paths is not None else None,
        call=({"times": cp_res.sol.calls, "prob": cp_res.call_prob, "sigma": cp_res.sol.lgm.sigma,
               "kappa": cp_res.sol.lgm.kappa} if callable_deal else None),
        kappa=dict(s.kappa), tied_capital=tied.mean(axis=0), receivable_rate=r_d, op_times=op_t, op_capital=op_k, op_rate=op_r,
        mutual_break={"at": mb.at, "side": mb.side, "time": tb} if mb is not None else None,
    )


# ---------------------------------------------------------------------------
# 손익분기
# ---------------------------------------------------------------------------
def _solve_leg(deal: Deal) -> tuple[str, int]:
    if deal.solve_on == "hedge":
        return "hedge", deal.hedge_trade.leg("pay")
    if deal.client_trade.form == "deposit":
        return "client", deal.client_trade.leg("pay")
    return "client", deal.client_trade.leg("receive")


def bump(deal: Deal, delta: float) -> Deal:
    """손익분기 조정 다리에 delta만큼 은행에 유리하게 조정한 거래 조합 (Trade.favoured 단위)."""
    if deal.solve_on == "hedge":
        return replace(deal, hedge_trade=deal.hedge_trade.favoured("pay", delta))
    return replace(deal, client_trade=deal.client_trade.favoured("receive", delta))


def fee_unit_pv(deal: Deal, m: MarketData, p: BankParams | None = None) -> float:
    """조정 단위 1(통화스왑·IRS: 금리 100%, FX 선도: 1원/외화 1단위)의 원화 현재가치.

    콜러블의 옵션 모형은 run과 같은 파라미터 p로 푼다 (None이면 기본값. L-111).
    """
    side, idx = _solve_leg(deal)
    tr = deal.hedge_trade if side == "hedge" else deal.client_trade
    if deal.hedge_trade.call is not None:
        return cl.unit_value(deal.client_trade, side, m, p or BankParams(), hedge=deal.hedge_trade)
    if tr.product == "FXFWD":
        return fx_unit_pv(tr, m)
    return leg_annuity_krw(tr.legs[idx], tr, m)


solve_leg_annuity = fee_unit_pv   # 이전 이름


# 손익분기 반복의 멈춤 기준: 남은 순마진이 조정 단위 가치의 이 비율 이하 (명목·만기와 무관하게 같은 정밀도. L-030)
BE_TOL_RATE = 1e-7     # 통화스왑·IRS: 0.001bp (연 소수) x 연금
BE_TOL_FX = 1e-4       # FX 선도: 0.0001원/외화 1단위 x 외화 명목 x DF


def breakeven_tol(deal: Deal, m: MarketData, p: BankParams | None = None) -> float:
    """손익분기 허용오차 (원) = 조정 단위 가치 x (0.001bp 또는 0.0001원)."""
    side, _ = _solve_leg(deal)
    tr = deal.hedge_trade if side == "hedge" else deal.client_trade
    return abs(fee_unit_pv(deal, m, p)) * (BE_TOL_FX if tr.product == "FXFWD" else BE_TOL_RATE)


@dataclass
class Breakeven:
    extra: float                # 조정 다리에 추가로 필요한 폭 (Trade.favoured 단위, 음수 = 여유)
    extra_upfront_krw: float    # 같은 부족분을 upfront로 받을 때 (음수 = 여유)
    unit_pv_krw: float          # 조정 단위 1의 원화 현재가치
    runs: list                  # (delta, Run) 반복 기록
    converged: bool = True      # 마지막 순마진이 허용오차 이내인지
    tol_krw: float = 0.0        # 쓴 허용오차 (원, breakeven_tol)

    @property
    def extra_bp_pa(self) -> float:
        """통화스왑: 연 bp."""
        return self.extra * 1e4

    @property
    def extra_se(self) -> float:
        """손익분기 폭의 몬테카를로 표준오차 (Trade.favoured 단위). 마지막 계산의 순마진 표준오차 / 단위 가치."""
        return self.runs[-1][1].net_se / self.unit_pv_krw


def breakeven(deal: Deal, m: MarketData, p: BankParams, base: Run | None = None,
              tol_krw: float | None = None, max_iter: int = 6) -> Breakeven:
    """순마진 = 0이 되는 조정폭. 조정이 익스포저를 바꾸므로 같은 난수로 다시 계산하며 할선법으로 찾는다.

    첫 추정은 부족분 / 단위 가치, 이후 할선법을 최대 max_iter번 (전체 계산은 최대 max_iter + 2번).
    멈춤 기준 tol_krw: 주지 않으면 breakeven_tol (조정 단위 가치 x 0.001bp, FX 선도 0.0001원). 명목이 작아도
    첫 선형 추정(라인피가 익스포저를 바꾸는 효과를 뺀 값)에서 멈추지 않는다.
    upfront 환산: upfront는 익스포저를 바꾸지 않으므로 지금 조건의 부족분(-순마진) 그대로.
    """
    base = base or run(deal, m, p)
    unit = fee_unit_pv(deal, m, p)
    if tol_krw is None:
        tol_krw = breakeven_tol(deal, m, p)
    runs = [(0.0, base)]
    d1 = -base.net / unit
    runs.append((d1, run(bump(deal, d1), m, p)))
    for _ in range(max_iter):
        (da, ra), (db, rb) = runs[-2], runs[-1]
        if abs(rb.net) < tol_krw or rb.net == ra.net:
            break
        dc = db - rb.net * (db - da) / (rb.net - ra.net)
        runs.append((dc, run(bump(deal, dc), m, p)))
    return Breakeven(extra=runs[-1][0], extra_upfront_krw=-base.net, unit_pv_krw=unit, runs=runs,
                     converged=abs(runs[-1][1].net) < tol_krw, tol_krw=tol_krw)


def annual_pnl(r: Run) -> list[dict]:
    """관리회계 기준 연도별 손익 (첫날 이익 인식, 이후 FVA 기대 비용, 할인 없음).

    FVA 비용: 구간 [t_i, t_i+1]의 사다리꼴 값을 구간 시작 연도에 넣는다. 조달이익 인정 시 E[B](해석적),
    불인정 시 E[max(B,0)].
    """
    p = r.params
    t, dt = r.times, np.diff(r.times)
    b = r.fund_expected if p.recognise_fba else r.fund_need
    seg = (b[:-1] + b[1:]) / 2 * dt * r.ftp
    rows = []
    years = max(1, int(np.ceil(t[-1] - 0.05)))   # 결제 지연으로 생긴 며칠짜리 끝 구간은 마지막 해에 합친다
    year_of = np.minimum(np.floor(t[:-1] + 1e-9), years - 1)
    for y in range(years):
        sel = year_of == y
        rows.append({
            "연도": y + 1,
            "첫날 이익": r.day1 if y == 0 else 0.0,
            "FVA 비용": -float(seg[sel].sum()),
            "평균 RWA": float(np.mean(sum(r.rwa.values())[:-1][sel])),
            "평균 필요자본": float(np.mean(r.total_capital[:-1][sel])),
        })
    return rows
