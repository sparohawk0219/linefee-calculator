"""거래·상대방·은행 파라미터 입력 모델.

방향은 모두 은행 기준이다. receive = 은행이 받는 다리, pay = 은행이 내는 다리.
고객 거래와 헤지 거래를 각각 Trade로 둔다. 헤지는 기본이 고객 거래의 미러(방향만 반대)이고,
직접 입력하면 쿠폰·명목이 달라도 된다.
"""
from dataclasses import dataclass, field, replace

import numpy as np

# BA-CVA 위험가중치 (시행세칙 별표3 313.(2), CRE50.16). (투자등급, 투기등급·무등급)
BA_CVA_RW = {
    "국가·중앙은행·MDB": (0.005, 0.020),
    "지방정부·정부보증 비금융·공공기관": (0.010, 0.040),
    "금융기관(정부보증 금융 포함)": (0.050, 0.120),
    "소재·에너지·산업재·농업·제조·광업": (0.030, 0.070),
    "소비재·운송·보관·사무지원": (0.030, 0.085),
    "기술·통신": (0.020, 0.055),
    "보건·유틸리티·전문기술서비스": (0.015, 0.050),
    "기타": (0.050, 0.120),
}


NON_DELIVERABLE = {"BRL"}     # 인도 불가 통화: 이 통화 다리가 있는 거래는 ND(차액결제)만 된다 (M42)
ND_SETTLE = "USD"             # ND 결제통화 (일괄 USD, M42)


@dataclass
class Leg:
    ccy: str                     # KRW, USD, JPY, BRL
    notional: float              # 해당 통화 금액 (예: 100억엔 = 1e10)
    direction: str               # "receive" | "pay" (은행 기준)
    kind: str = "fixed"          # "fixed" | "float" | "zero" (제로: 기간마다 (1 + 금리 x 일수 비율)로 복리, 만기에 명목 x (누적 - 1) 한 번)
    rate: float = 0.0            # fixed·zero: 연 금리, float: 가산 스프레드 (소수)
    freq: int = 1                # 연 지급 횟수 (지급일은 MarketData.schedule: 실제 영업일·결제일 기준)
    day_count: str = "ACT/365"   # 이자 일수 계산: "ACT/365"(ACT/365F) | "ACT/360" | "BUS/252"(브라질 영업일/252, 지수 복리, M41)
    final_exchange: bool = True  # 만기 원금 교환. 거래일 원금 교환은 현물 결제로 보고 제외
    discount: str = "csa"        # 할인 커브 (MarketData.disc_for): "csa" USD 현금 담보, "krw" KRW 현금 담보(CD 커브),
                                 # "local" 자국 통화 담보. 담보 상대방 거래는 build_deal이 상대방 CSA 통화로 정한다 (M24)

    @property
    def sign(self) -> float:
        return 1.0 if self.direction == "receive" else -1.0

    def flipped(self) -> "Leg":
        return replace(self, direction="pay" if self.direction == "receive" else "receive")


def exponential(leg: Leg) -> bool:
    """BUS/252 다리는 브라질 관행대로 지수 복리: 기간 이자 = 명목 x ((1 + 금리)^(영업일/252) - 1) (M41)."""
    return leg.day_count == "BUS/252"


def period_growth(leg: Leg, accr: np.ndarray) -> np.ndarray:
    """기간별 (1 + 기간 이자율). 단리 1 + 금리 x 일수 비율, BUS/252는 (1 + 금리)^일수 비율."""
    accr = np.asarray(accr, dtype=float)
    return (1 + leg.rate) ** accr if exponential(leg) else 1 + leg.rate * accr


def fixed_amounts(leg: Leg, accr: np.ndarray) -> np.ndarray:
    """고정·제로 다리의 기간별 지급액 (원금 제외). 제로는 마지막 지급일에만 명목 x (prod(기간 증가율) - 1)."""
    accr = np.asarray(accr, dtype=float)
    if leg.kind == "zero":
        out = np.zeros_like(accr)
        out[-1] = leg.notional * (np.prod(period_growth(leg, accr)) - 1)
        return out
    if exponential(leg):
        return leg.notional * ((1 + leg.rate) ** accr - 1)
    return leg.notional * leg.rate * accr


def rate_derivative(leg: Leg, accr: np.ndarray) -> np.ndarray:
    """기간별 지급액의 금리 미분 d(지급액)/d(금리) (원금 제외). 단리 고정은 명목 x 일수 비율."""
    accr = np.asarray(accr, dtype=float)
    if leg.kind == "zero":
        out = np.zeros_like(accr)
        g = period_growth(leg, accr)
        if exponential(leg):
            a = accr.sum()
            out[-1] = leg.notional * a * (1 + leg.rate) ** (a - 1)
        else:
            out[-1] = leg.notional * np.prod(g) * np.sum(accr / g)
        return out
    if exponential(leg):
        return leg.notional * accr * (1 + leg.rate) ** (accr - 1)
    return leg.notional * accr


def zero_accrual(leg: Leg, accr: np.ndarray, k: int) -> float:
    """제로 다리의 k번째 지급일(0부터)까지 누적 계수 prod_{i<=k}(기간 증가율)."""
    return float(np.prod(period_growth(leg, np.asarray(accr[: k + 1], dtype=float))))


@dataclass
class CallSpec:
    """콜(조기 종료) 조건 (DECISIONS M31). 콜일 = 고정·제로 다리 지급일 중 시작일부터 first년 이후, 연 freq회 (만기일 제외).

    holder: 콜 권리자. 고객 거래는 "bank"(은행이 고객에게서 산 권리), 헤지는 "counterparty"(딜러가 은행에게서 산 권리).
    딜러가 시장 기준으로 최적 콜하고, 은행은 같은 날 고객 거래를 콜한다 (동시 행사).
    """
    first: float = 1.0           # 콜 금지 기간 (년)
    freq: int = 1                # 연 콜 횟수 (고정·제로 다리 지급 횟수의 약수)
    holder: str = "bank"

    def flipped(self) -> "CallSpec":
        return replace(self, holder="counterparty" if self.holder == "bank" else "bank")


BREAK_SIDES = ("client", "hedge", "both")


@dataclass
class MutualBreak:
    """Mutual Break (DECISIONS M38): N년 시점 1회, 양쪽 누구나 그 시점 시장가(MTM)로 정산하고 끝낼 수 있다. 무조건 실행으로 본다.

    side: 조항이 붙은 거래. "client" 고객 거래(N년에 고객과 정산, 남은 헤지는 해지), "hedge" 헤지 거래(N년에 남은 기간을
    다시 헤지), "both" 둘 다(둘 다 정산, 남는 거래 없음). 정산 시점은 조항이 붙은 거래의 N년 이후 첫 지급일 (pricing.break_time).
    """
    at: float                    # N (년, 시작일 기준)
    side: str = "both"

    def __post_init__(self):
        if self.side not in BREAK_SIDES:
            raise ValueError(f"Mutual Break 거래는 {' / '.join(BREAK_SIDES)} 중 하나 (받은 값: {self.side})")
        if not self.at > 0:
            raise ValueError("Mutual Break 시점은 0년보다 커야 함")

    @property
    def on_client(self) -> bool:
        return self.side in ("client", "both")

    @property
    def on_hedge(self) -> bool:
        return self.side in ("hedge", "both")


@dataclass
class Trade:
    legs: list
    maturity: float              # 년 (개월 단위로 반올림해 시작일 + 만기로 만기일을 잡는다)
    product: str = "CCS"         # "CCS" | "FXFWD" | "IRS" (원화 IRS·달러 OIS, 같은 통화 두 다리)
    call: CallSpec | None = None # 콜러블 (IRS만, M31)
    form: str = "swap"           # "swap" | "deposit" (예금형 고객 거래: 은행 지급 다리 하나, 만기 원금 포함. 거래일에 원금을 받는다)
    nd: bool = False             # ND(차액결제, M42): USD가 아닌 다리의 현금흐름을 고정일 환율로 USD로 바꿔 결제일에 USD로 주고받는다

    def __post_init__(self):
        if self.nd and self.product not in ("CCS", "FXFWD"):
            raise ValueError("ND(차액결제)는 통화스왑·FX 선도만 가능")
        if not self.nd and any(l.ccy in NON_DELIVERABLE for l in self.legs):
            raise ValueError(f"{'·'.join(sorted(NON_DELIVERABLE & self.currencies))}는 인도 불가 통화라 ND(차액결제)로만 거래한다")

    def mirrored(self) -> "Trade":
        return replace(self, legs=[leg.flipped() for leg in self.legs], call=self.call.flipped() if self.call else None)

    def leg(self, direction: str) -> int:
        """해당 방향 다리의 위치 (2다리 거래 가정)."""
        return next(i for i, l in enumerate(self.legs) if l.direction == direction)

    def bumped(self, idx: int, delta: float) -> "Trade":
        """idx 다리의 금리(고정) 또는 스프레드(변동)를 delta만큼 바꾼 거래."""
        legs = list(self.legs)
        legs[idx] = replace(legs[idx], rate=legs[idx].rate + delta)
        return replace(self, legs=legs)

    def favoured(self, side: str, delta: float) -> "Trade":
        """은행에 유리하게 delta만큼 조건을 바꾼 거래 (라인피 반영, 손익분기 조정에 쓴다).

        통화스왑: side 다리의 금리(변동이면 스프레드)를 바꾼다. delta는 연 소수 (10bp = 0.001)
                  side="receive"면 올리고, "pay"면 내린다.
        FX 선도: 가격 통화 다리(price_leg: KRW, 없으면 USD가 아닌 다리) 금액을 delta(가격 통화/기준 통화 1단위)
                 x 기준 통화 명목만큼 바꾼다 (선도환율 마진). 그 다리를 받으면 늘리고, 내면 줄인다. side는 쓰지 않는다.
        """
        if self.product == "FXFWD":
            k = price_leg(self)
            fx_leg = self.legs[1 - k]
            legs = list(self.legs)
            sgn = 1.0 if legs[k].direction == "receive" else -1.0
            legs[k] = replace(legs[k], notional=legs[k].notional + sgn * delta * fx_leg.notional)
            return replace(self, legs=legs)
        if self.form == "deposit":   # 예금: 은행이 주는 금리를 낮춘다
            return self.bumped(self.leg("pay"), -delta)
        return self.bumped(self.leg(side), delta if side == "receive" else -delta)

    @property
    def currencies(self) -> set:
        return {l.ccy for l in self.legs}

    @property
    def calendar_ccys(self) -> tuple:
        """일정·시뮬레이션 통화. ND는 결제통화(USD)를 더한다 (결제일은 USD 영업일, USD 금리·환율 요인 필요)."""
        return tuple(sorted(self.currencies | ({ND_SETTLE} if self.nd else set())))


def price_leg(trade: "Trade") -> int:
    """FX 선도의 가격 통화 다리 위치 (선도환율 = 가격 통화 / 기준 통화). KRW 다리, 없으면 USD가 아닌 다리 (USDBRL: BRL)."""
    ccys = [l.ccy for l in trade.legs]
    if "KRW" in ccys:
        return ccys.index("KRW")
    if "USD" in ccys:
        return 1 - ccys.index("USD")
    return trade.leg("pay")


# 적격 CCP에 대한 청산회원 거래익스포져의 SA-CCR 최소 리스크 담보기간 (영업일). 별표3 296.사: 장외파생상품은 10영업일
# (267.카.(2)의 중앙청산거래 5영업일에 대한 특칙). CCP IM 보유기간(BankParams.ccp_im_mpor_days)과는 다른 값이다.
CCP_REG_MPOR_DAYS = 10
VM_COLLATERAL_KINDS = ("cash", "bond")   # CSA.vm_collateral 값 (M37)


@dataclass
class CSA:
    vm: bool = False             # VM 일일 교환 (임계치 0, 최소이전금액 0, 정산 지연 0 가정)
    im: bool = False             # IM 양방향 (SIMM 단독, 임계치 없음)
    reg_mpor_days: int = 10      # SA-CCR 규제 MPOR
    im_haircut: float = 0.04     # 받은 IM(채권) 담보차감률 (NICA에 반영)
    ccy: str = "USD"             # VM 담보 통화 (조달 스프레드 선택)
    ccp: bool = False            # 적격 CCP: 은행이 IM 일방 납부(VaR 근사), CVA 자본 면제, 신용 RW 2%
    vm_collateral: str = "cash"  # VM 담보 종류 (M37): "cash" 현금 | "bond" 채권 (신용은 담보 인정, 조달은 무담보와 같음)
    vm_haircut: float | None = None   # 채권 VM 추가 담보차감률 h (SA-CCR). None이면 BankParams.bond_vm_haircut

    def __post_init__(self):
        if self.vm_collateral not in VM_COLLATERAL_KINDS:
            raise ValueError(f"VM 담보 종류는 {' / '.join(VM_COLLATERAL_KINDS)} 중 하나 (받은 값: {self.vm_collateral})")
        if self.vm_collateral == "bond" and (not self.vm or self.ccp):
            raise ValueError("채권 VM 담보는 VM CSA(CCP 아님)일 때만")
        if self.vm_haircut is not None and not 0.0 <= self.vm_haircut < 1.0:
            raise ValueError("채권 VM 담보차감률은 0 이상 1 미만")


@dataclass
class Counterparty:
    name: str
    credit_rw: float             # 신용위험 위험가중치
    cva_rw: float                # BA-CVA 위험가중치
    pd: float = 0.0              # 연 부도율 (E/L용, 기본내부등급법이면 RW에도)
    lgd: float = 0.60
    csa: CSA = field(default_factory=CSA)
    irb: bool = False            # True면 credit_rw 대신 기본내부등급법 RW (별표3 120, PD 하한 0.05%, 감독 LGD)
    irb_lgd: float = 0.40        # 기본내부등급법 감독 LGD: 기업 40%, 금융기관 45% (별표3 124.나)
    sales_eok: float | None = None   # 연 매출액 (억원). 700억 이하면 중소기업 상관계수 조정 (별표3 120.나)
    interbank: bool = False      # 은행간(금융기관·CCP) 상대방. 은행 관리회계 E/L 비교(bank_el, M30)에서 30%만 부과. 라인피 계산에는 안 쓴다


def untradable(cp: "Counterparty") -> str | None:
    """거래불가 사유 (없으면 None). 부도 등급(PD 100%) 상대방은 라인피를 계산하지 않는다 (DECISIONS M25, Run C L-060).

    PD 100%에서는 E/L이 시간 격자에 따라 바뀌는 인공값이 되고 기본내부등급법 RW가 0이라 라인피가 PD 2~11% 상대방보다 낮게 나온다.
    """
    if cp is not None and cp.pd >= 1.0:
        return f"{cp.name}: 부도 등급(PD 100%) 상대방은 거래불가입니다 (라인피를 계산하지 않음, DECISIONS M25)"
    return None


@dataclass
class BankParams:
    capital_ratio: float = 0.13          # CET1 목표비율
    hurdle_after_tax: float = 0.10
    tax_rate: float = 0.275
    ftp_spread: float = 0.0012           # USD 현금 담보 조달 FTP - CSA 이자(SOFR)
    ftp_spread_krw: float = 0.0012       # KRW 현금 담보 조달: KRW FTP - KRW 담보 이자. VM 담보 통화가 KRW인 상대(CCP 원화 IRS, KRW CSA 양자 딜러)의 FVA
                                         # (확인 필요: 임시로 USD와 같게)
    kva_funding_spread: float = 0.0010   # KVA 조달금리 = CD(원화 IRS) 커브 선도 + alpha. alpha 기본 10bp
    kva_funding: str = "krw_irs"         # KVA r(t)의 KRW 기준 커브: "krw_irs"(CD·IRS, 확정) | "krw_ccs"(USD 담보 KRW, 비교용)
    ccp_im_mpor_days: int = 5            # CCP IM 보유기간 (영업일)
    ccp_im_conf: float = 0.99            # CCP IM 신뢰수준
    recognise_fba: bool = True
    ba_cva_marginal_factor: float = 0.5  # 은행 CVA 포트폴리오 대비 증분 (완전 분산 시 rho = 0.5)
    ba_cva_ds: float = 0.65
    ba_cva_alpha: float = 1.4
    im_funding_spread: float = 0.0       # 낸 IM 조달 비용 (MVA)
    bond_vm_haircut: float = 0.0         # 채권 VM 추가 담보차감률 h (M37): h > 0이면 받은 채권만 차감: SA-CCR RC = max(h x max(V, 0) - NICA, 0).
                                         # 기본 0 = 현금 VM과 같음 (CSA 적격담보 금액이 이미 차감률 반영). 상대별 CSA.vm_haircut이 우선
    # 운영위험 자본 (신 표준방법 근사, M28): 첫날 이익 D가 영업지수 BI의 금융 요소에 op_risk_years년 동안 D / op_risk_years씩 들어간다.
    # 추가 운영위험 자본 = BI 한계계수(BIC) x ILM x D / op_risk_years. KVA에 (h - r)로 반영 ("KVA (운영위험)")
    op_risk_bic: float = 0.15            # BI 한계계수 (신 표준방법 BIC 구간 계수. 기본 15%, 0이면 미반영)
    op_risk_ilm: float = 1.0             # 내부손실승수 ILM
    op_risk_years: int = 3               # BI 평균 기간 (년)
    processing_cost_krw: float = 0.0     # 건당 처리·관리 비용 (원, 현재가치). "처리 비용" 항목으로 순마진에서 뺀다
    vm_mpor_days: int = 10               # VM 상대 E/L의 마진 기간 (영업일, M40): 부도 뒤 정산까지 가치 변동 손실. 0이면 미반영
    break_cost_bp: float = 0.0           # Mutual Break(M38) 한쪽만 정산될 때 남는 헤지의 해지·재헤지 비용 (연 bp, 남은 기간 원화 연금계수 x 원화 명목)
    simm_version: str = "2.8+2512"
    rate_vol_scale: float = 1.0
    rate_mean_reversion: float | None = None   # 금리 평균회귀 kappa. None = 스냅샷 과거 추정치(없으면 0), 값 = 관리자 입력 (M26)
    n_paths: int = 10000                 # 몬테카를로 경로 수 기본값 (DECISIONS M29). 5,000은 시드 변동 0.2~0.3bp
    dt: float = 0.25                     # 시뮬레이션 최대 간격 (년)
    min_steps: int = 24                  # 최소 구간 수 (단기 거래의 적분 정확도)
    antithetic: bool = True              # 대조 난수 (경로 i와 i + n/2가 부호만 반대)
    seed: int = 11

    def problems(self) -> list[str]:
        """파라미터 범위 위반 목록 (앱 입력 위젯의 min/max와 같은 조건). 금리 평균회귀 kappa는 음수를 허용하므로 검사하지 않는다."""
        errs = []
        if not 0.0 <= self.tax_rate < 1.0:
            errs.append("세율은 0% 이상 100% 미만")
        for name, v in (("CET1 목표비율", self.capital_ratio), ("세후 요구수익률", self.hurdle_after_tax),
                        ("BA-CVA 한계계수", self.ba_cva_marginal_factor), ("금리 변동성 배수", self.rate_vol_scale),
                        ("운영위험 BIC", self.op_risk_bic), ("운영위험 ILM", self.op_risk_ilm),
                        ("건당 처리 비용", self.processing_cost_krw), ("Mutual Break 해지·재헤지 비용", self.break_cost_bp)):
            if v < 0.0:
                errs.append(f"{name}은 0 이상")
        if self.op_risk_years < 1:
            errs.append("운영위험 BI 평균 기간은 1년 이상")
        if not 0 <= self.vm_mpor_days <= 250:
            errs.append("VM 상대 E/L 마진 기간은 0~250영업일")
        if not 0.0 <= self.bond_vm_haircut < 1.0:
            errs.append("채권 VM 담보차감률은 0% 이상 100% 미만")
        return errs

    def ftp_for(self, ccy: str) -> float:
        """담보 통화별 조달 스프레드."""
        return self.ftp_spread_krw if ccy == "KRW" else self.ftp_spread

    @property
    def cost_of_capital(self) -> float:
        """세전 요구수익률 = 세후 / (1 - 세율)."""
        return self.hurdle_after_tax / (1 - self.tax_rate)


@dataclass
class Deal:
    client_trade: Trade          # 은행 vs 고객 (수수료 반영 후 조건)
    hedge_trade: Trade           # 은행 vs 헤지 딜러 (수수료 반영 후 조건)
    client: Counterparty
    dealer: Counterparty
    upfront_krw: float = 0.0     # 고객·딜러가 거래일에 현금으로 내는 수수료 (원)
    solve_on: str = "client"     # 손익분기 조정 다리: "client" = 고객 수취 다리, "hedge" = 헤지 지급 다리
    mutual_break: MutualBreak | None = None   # Mutual Break (M38). 콜러블과 함께 쓰지 않는다


def vm_haircut(csa: CSA, p: BankParams) -> float:
    """SA-CCR에 쓰는 VM 담보차감률 (M37). VM이 아니거나 현금이면 0, 채권이면 CSA 값(없으면 BankParams.bond_vm_haircut)."""
    if not csa.vm or csa.vm_collateral != "bond":
        return 0.0
    return p.bond_vm_haircut if csa.vm_haircut is None else csa.vm_haircut


def collateral_discount(cp: Counterparty | None) -> str | None:
    """상대방 VM 담보 통화에 맞는 다리 할인 종류 (DECISIONS M24). USD 현금 -> "csa", KRW 현금 -> "krw", 무담보 -> None."""
    if cp is None or not cp.csa.vm:
        return None
    if cp.csa.ccy not in ("USD", "KRW"):
        raise ValueError(f"{cp.name}: VM 담보 통화 {cp.csa.ccy}의 할인 커브가 없습니다 (USD·KRW만)")
    return "krw" if cp.csa.ccy == "KRW" else "csa"


def collateralised(trade: Trade, cp: Counterparty | None) -> Trade:
    """다리 할인을 상대방 담보 통화 커브로 바꾼 거래 (DECISIONS M24). 무담보 상대방이면 그대로 (기존 방식)."""
    kind = collateral_discount(cp)
    if kind is None:
        return trade
    return replace(trade, legs=[replace(l, discount=kind) for l in trade.legs])


def fee_delta(trade: Trade, fee: float) -> float:
    """화면 단위 수수료를 Trade.favoured의 delta로. 통화스왑: 연 bp → 소수, FX 선도: 원/외화 1단위 그대로."""
    return fee if trade.product == "FXFWD" else fee / 1e4


def deposit_hedge(deposit: Trade, float_freq: int | None = None) -> Trade:
    """예금의 BTB 헤지 (M33): 딜러에게서 예금과 같은 쿠폰(이표·제로, 원금 없음)을 받고 변동금리(스프레드 0)를 낸다.
    변동 다리는 원화 CD 분기, 달러 SOFR 연 1회. 딜러가 콜 보유 (딜러가 콜하면 은행도 예금을 조기상환)."""
    leg = deposit.legs[0]
    recv = replace(leg, direction="receive", final_exchange=False)
    flt = replace(leg, kind="float", rate=0.0, direction="pay", final_exchange=False,
                  freq=float_freq or (4 if leg.ccy == "KRW" else 1))
    call = replace(deposit.call, holder="counterparty") if deposit.call else None
    return Trade([recv, flt], deposit.maturity, deposit.product, call=call)


def build_deal(client_trade: Trade, client: Counterparty, dealer: Counterparty,
               hedge: Trade | None = None, fee_location: str = "client",
               fee: float = 0.0, upfront_krw: float = 0.0, mutual_break: MutualBreak | None = None) -> Deal:
    """거래 조합을 만든다. client_trade는 라인피를 넣기 전 조건이다.

    hedge=None이면 BTB 헤지: 고객 거래와 같은 조건(넘어온 오프마켓 포함), 방향만 반대, 라인피 제외.
    hedge를 주면 그 조건 그대로 쓴다 (딜러 라인 Par 헤지 pricing.market_hedge(..., dealer), 또는 직접 입력).
    다리 할인은 상대방 담보 통화 커브로 정한다 (collateralised, M24): 고객 거래는 고객 CSA, 헤지는 딜러(CCP) CSA.
    무담보 상대방의 거래는 넘어온 다리 할인 그대로다.
    라인피 fee (통화스왑: 연 bp, FX 선도: 원/외화 1단위)는
      fee_location="client": 고객 거래에 반영 (고객이 내는 다리 가산 / 선도환율 마진)
      fee_location="hedge":  BTB 헤지에서 딜러에 주는 다리 차감
      fee_location="upfront": running 없음, upfront_krw만 (BTB 전용)
    mutual_break: N년 Mutual Break (M38). 거래 조건(금리)은 바꾸지 않는다 (정산이 시장가라 옵션 가치 없음)
    """
    no_fee = client_trade
    if fee_location == "client" and fee:
        client_trade = no_fee.favoured("receive", fee_delta(no_fee, fee))
    if hedge is None:
        hedge = deposit_hedge(no_fee) if no_fee.form == "deposit" else no_fee.mirrored()
        if fee_location == "hedge" and fee:
            hedge = hedge.favoured("pay", fee_delta(hedge, fee))
    solve_on = "hedge" if fee_location == "hedge" else "client"
    return Deal(collateralised(client_trade, client), collateralised(hedge, dealer), client, dealer, upfront_krw,
                solve_on, mutual_break)
