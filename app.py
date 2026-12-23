"""라인피 계산기 대시보드.

    streamlit run app.py

거래 1건(고객)과 헤지(미러 자동 또는 직접 입력)를 넣으면 비용과 손익분기 수수료를 계산한다.
방법론과 근사 사항: docs/METHODOLOGY_v1.md
"""
import dataclasses
import hmac
import importlib
import sys
from dataclasses import replace
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

import linefee.bank_el
import linefee.callable
import linefee.curves
import linefee.engine
import linefee.market
import linefee.pricing
import linefee.regcap
import linefee.trade

# 서버 실행 중 엔진 파일이 바뀌면 다시 읽는다. Streamlit은 app.py만 다시 실행하고
# 이미 import한 하위 모듈은 그대로 둘 수 있어, 바뀐 계산 코드가 반영되지 않는 경우가 있었다.
_ENGINE = ["linefee.curves", "linefee.market", "linefee.trade", "linefee.engine", "simm", "linefee.regcap",
           "linefee.callable", "linefee.pricing", "linefee.bank_el"]   # simm은 linefee.regcap이 from simm import ...로 묶으므로 그보다 먼저


@st.cache_resource
def _engine_mtimes() -> dict:
    return {}


def _reload_engine_if_changed():
    seen = _engine_mtimes()
    now = {n: Path(sys.modules[n].__file__).stat().st_mtime for n in _ENGINE}
    if seen and now != seen:
        for n in _ENGINE:   # 의존 순서대로
            importlib.reload(sys.modules[n])
    seen.clear()
    seen.update(now)


_reload_engine_if_changed()

from linefee.market import (LEGACY_SNAPSHOT, SNAPSHOT, fetch, load, load_legacy,  # noqa: E402  (다시 읽은 뒤 이름을 묶는다)
                            snapshot_guide, swaption_mtimes)
from linefee.bank_el import bank_el  # noqa: E402
from linefee.engine import KAPPA_FLOOR, leg_annuity_krw, leg_value_today, trade_value_today  # noqa: E402
from linefee.pricing import (Run, annual_pnl, breakeven, fee_unit_pv, market_gap,  # noqa: E402
                             market_hedge, par_client, run)
from linefee import callable as cl  # noqa: E402
from linefee.trade import (BA_CVA_RW, CCP_REG_MPOR_DAYS, CSA, NON_DELIVERABLE, BankParams, CallSpec,  # noqa: E402
                           Counterparty, Leg, MutualBreak, Trade, build_deal, fee_delta, price_leg, untradable)
from linefee.trade import exponential as leg_is_exp  # noqa: E402
from ui import ccf, store  # noqa: E402

OKU = 1e8
CCYS = ["KRW", "USD", "JPY", "BRL"]
UNIT = {"KRW": (1e8, "억원"), "JPY": (1e8, "억엔"), "USD": (1e6, "백만달러"), "BRL": (1e6, "백만헤알")}
CCY_NAME = {"KRW": "원", "USD": "달러", "JPY": "엔", "BRL": "헤알"}
NO_FLOAT = {"KRW", "BRL"}   # 화면에서 고정금리만 받는 통화 (원화 CCS 다리 관행, BRL은 변동 지표 커브 없음)
CCP_NAME, CCP_RW = "CCP (KRX·LCH)", 0.02   # 원화 IRS·달러 OIS의 CCP 헤지 상대 (적격 CCP, 거래 익스포저 위험가중치 2%). BTB·딜러 라인은 IRS_HEDGES에서 고른다
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"]   # 범주색 1~4번 (고정 순서)
BTB, LINE, DIRECT = "BTB (같은 조건)", "딜러 라인 (Par)", "직접 입력"
HEDGE_MODES = {BTB: "btb", LINE: "line", DIRECT: "direct"}
IRS_HEDGES = {"CCP": "ccp", "BTB (딜러)": "btb", "딜러 라인 (Par)": "line"}   # 원화 IRS·달러 OIS 헤지 상대
CALL_HEDGES = {"BTB (딜러)": "btb", "딜러 라인 (Par)": "line"}   # 콜러블은 청산 불가 (M31)
MB_SIDES = {"없음": None, "고객 거래": "client", "헤지 거래": "hedge", "둘 다": "both"}   # Mutual Break 조항 위치 (M38)
MB_TEXT = {"client": "고객 거래", "hedge": "헤지 거래", "both": "고객·헤지 거래"}
CALL_FORMS = ["스왑", "예금"]
CALL_KINDS = ["이표", "제로"]


PRODUCTS = {"CCS": "통화스왑", "FXFWD": "FX 선도", "KRWIRS": "원화 IRS", "USDOIS": "달러 OIS"}
# 원화 IRS·달러 OIS 관행: (통화, 연 지급 횟수, 일수 계산, 변동금리). 고정·변동 다리 같은 관행, CCP 청산
MAT_MIN, MAT_MAX = 0.25, 30.0   # 만기 범위 (년). 30년 초과는 커브 자료가 없다


def mat_ok(mat) -> bool:
    return mat is not None and MAT_MIN <= mat <= MAT_MAX


def nz(x: float, nd: int = 2) -> float:
    """화면 표시에서 -0.00이 나오지 않게: 표시 자릿수로 반올림해 0이면 0."""
    return 0.0 if round(x, nd) == 0 else x


IRS_CONV = {"KRWIRS": ("KRW", 4, "ACT/365", "CD 91일"), "USDOIS": ("USD", 1, "ACT/360", "SOFR 후취 복리")}
FLOAT_INDEX = {"USD": "SOFR", "JPY": "TONA", "KRW": "CD 91일"}
IRS_DIRS = ["은행 고정 수취 (고객 고정 지급)", "은행 고정 지급 (고객 고정 수취)"]
PRESETS = ["엔/원 30년 CCS (공공기관 A 중개)", "USD/KRW 5년 CCS (기업)", "USD/KRW 1년 FX 선도 (기업)",
           "원화 IRS 5년 (기업, 고정 지급)", "달러 OIS 3년 (기업, 고정 지급)"]


def nd_on(ccys) -> bool:
    """ND(차액결제) 여부: 화면 선택, 인도 불가 통화(BRL)가 있으면 항상 ND (M42)."""
    return bool(st.session_state.get("nd")) or bool(NON_DELIVERABLE & set(ccys))


def pair_price(a: str, b: str) -> int:
    """FX 선도 두 다리 통화 (a, b) 중 가격 통화 위치 (trade.price_leg 규칙: KRW, 없으면 USD가 아닌 쪽)."""
    return price_leg(Trade([Leg(a, 1.0, "receive"), Leg(b, 1.0, "pay")], 1.0, "FXFWD", nd=True))


def fx_units(trade: Trade) -> tuple[int, str, str, int]:
    """FX 선도 화면 단위 (배수, 단위 이름, 숫자 뒤 글자, 소수 자리). 원/외화 1단위(엔은 100엔당),
    KRW 다리가 없으면 가격 통화/기준 통화 1단위 (USDBRL NDF: 헤알/달러, 소수 4자리)."""
    k = price_leg(trade)
    p, b = trade.legs[k].ccy, trade.legs[1 - k].ccy
    if p == "KRW":
        qu = 100 if b == "JPY" else 1
        return qu, ("원/100엔" if qu == 100 else "원/외화 1단위"), "원", 2
    return 1, f"{CCY_NAME[p]}/{CCY_NAME[b]}", CCY_NAME[p], 4


def fee_loc_label(loc: str, fx: bool) -> str:
    if loc == "hedge":
        return "헤지 선도환율 마진" if fx else "딜러에게 주는 다리에서 차감"
    return "고객 선도환율 마진" if fx else "고객이 내는 다리에 가산"


def money_ko(amount: float, ccy: str) -> str:
    """금액을 사람이 읽는 말로 (예: 2억 달러, 3,000만 달러, 1조 2,000억원). 입력 칸 옆 확인용."""
    name = CCY_NAME[ccy]
    v = round(abs(amount))
    if v < 10_000:
        return f"{v:,}{name}"
    parts = []
    for size, unit in ((10**12, "조"), (10**8, "억"), (10**4, "만")):
        n, v = divmod(v, size)
        if n:
            parts.append(f"{n:,}{unit}")
    return " ".join(parts[:2]) + (name if ccy == "KRW" else f" {name}" if ccy == "USD" else name)


def leg_words(leg: Leg) -> str:
    """다리 하나를 한 문장 조각으로: '엔 100억엔 고정 4.0700%' 처럼."""
    amt = f"{leg.ccy} {money_ko(leg.notional, leg.ccy)}"
    if leg.kind == "fixed" and leg.rate != 0:
        return f"{amt} 고정 {leg.rate * 100:.4f}%"
    if leg.kind == "zero":
        return f"{amt} 제로 {leg.rate * 100:.4f}% (연 복리, 만기·콜일에 누적 지급)"
    if leg.kind == "float":
        return f"{amt} {FLOAT_INDEX[leg.ccy]} + {leg.rate * 1e4:.2f}bp"
    return amt


MARKETS = {"최신 (블룸버그 스냅샷)": "latest", "엔/원 검토 기준 (2026-11-11, KRW·JPY만)": "legacy"}

st.set_page_config(page_title="라인피 계산기", layout="wide")

if not SNAPSHOT.exists():   # 스냅샷은 로컬 전용: 트레이스백 대신 안내하고 멈춘다
    st.error("시장 스냅샷이 없어 계산할 수 없습니다.")
    st.code(snapshot_guide(SNAPSHOT), language=None)
    st.stop()
if not LEGACY_SNAPSHOT.exists():   # 회귀 기준 스냅샷이 없으면 그 선택지만 뺀다
    MARKETS.pop("엔/원 검토 기준 (2026-11-11, KRW·JPY만)")


# ---------------------------------------------------------------------------
# 시장 데이터
# ---------------------------------------------------------------------------
@st.cache_resource
def _load_market(source: str, engine_version: tuple, snapshot_mtime: float, swpt_mtimes: tuple = ()):
    # engine_version: 엔진 파일 수정 시각. 엔진이 바뀌면 키가 달라져 시장 객체도 새 클래스로 다시 만든다
    # snapshot_mtime: 스냅샷 파일 수정 시각. 앱 밖에서 스냅샷을 새로 받아도 키가 바뀌어 다시 읽는다
    # swpt_mtimes: 스왑션 파일(swaption_snapshot.json, 데이터 폴더의 swaption_vol_KRW.csv) 수정 시각 (L-101)
    return load_legacy() if source == "legacy" else load()


def get_market(source: str):
    path = LEGACY_SNAPSHOT if source == "legacy" else SNAPSHOT
    mtime = path.stat().st_mtime if path.exists() else 0.0
    return _load_market(source, tuple(sorted(_engine_mtimes().items())), mtime, swaption_mtimes())


get_market.clear = _load_market.clear


# ---------------------------------------------------------------------------
# 예시 거래
# ---------------------------------------------------------------------------
def _set_leg(prefix, ccy, amt, kind="fixed", rate=0.0, spread=0.0, freq=1, dc="ACT/365", fx_end=True):
    ss = st.session_state
    ss[prefix + "ccy"], ss[prefix + "amt"], ss[prefix + "kind"] = ccy, float(amt), kind
    ss[prefix + "rate"], ss[prefix + "spread"] = float(rate), float(spread)
    ss[prefix + "freq"], ss[prefix + "dc"], ss[prefix + "fx_end"] = freq, dc, fx_end


def _set_names(client, dealer=None):
    """예시의 상대방: 마스터 이름 (저장된 마스터에 없으면 화면을 그릴 때 비워 직접 고르게 한다)."""
    ss = st.session_state
    ss["cl_name"] = ss["_preset_cl_name"] = client
    if dealer:
        ss["dl_name"] = ss["_preset_dl_name"] = dealer


def load_preset():
    ss = st.session_state
    name = ss.get("preset")
    if name is None:   # 직접 입력 중 (예시를 고르지 않음)
        ss.pop("_preset_unmatched", None)
        return
    m = get_market(MARKETS[ss["market_src"]])
    if name.startswith(("USD/KRW", "달러 OIS")) and "USD" not in m.spot:   # 엔/원 검토 기준 스냅샷에는 USD가 없다 (L-059)
        ss["_preset_msg"] = (f"'{name}'은(는) 선택한 시장 기준({ss['market_src']})에 USD 자료가 없어 불러올 수 없습니다. "
                             "입력은 그대로 두고 이전 예시 선택으로 되돌렸습니다. 최신 시장 기준으로 바꾸면 쓸 수 있습니다.")
        ss["preset"] = ss.get("_last_preset", PRESETS[0])
        return
    ss["_last_preset"] = name
    ss["mb_side"] = "없음"   # 예시에는 Mutual Break가 없다
    ss["nd"] = False         # 예시는 모두 인도 거래
    ss["upfront_oku"] = 0.0
    ss.pop("_preset_unmatched", None)
    if name == "엔/원 30년 CCS (공공기관 A 중개)":
        ss["product"], ss["mat"] = "CCS", 30.0
        _set_leg("cr_", "KRW", 100 * m.spot_quote["JPY"], rate=4.03, dc="ACT/360")
        _set_leg("cp_", "JPY", 100, rate=4.07)
        _set_names("공공기관 A", "딜러 B")
        ss["h_mode"], ss["fee_loc"], ss["fee_bp"] = BTB, "고객 다리 running", 10.0
    elif name == "USD/KRW 5년 CCS (기업)" and "USD" in m.spot:
        ss["product"], ss["mat"] = "CCS", 5.0
        # 시장가 KRW 금리 (KRW 고정 분기 ACT/365 vs SOFR 분기 ACT/360, 현물 호가 기준 명목)
        probe = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive", rate=0.03, freq=4),
                       Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 5.0)
        par = par_client(probe, m).legs[0].rate
        _set_leg("cr_", "KRW", 100 * m.spot_quote["USD"] / 100, rate=round(par * 100, 4), freq=4, dc="ACT/365")
        _set_leg("cp_", "USD", 100, kind="float", spread=0.0, freq=4, dc="ACT/360")
        _set_names("기업 C", "딜러 B")
        ss["h_mode"], ss["fee_loc"], ss["fee_bp"] = LINE, "고객 다리 running", 10.0
    elif name == "USD/KRW 1년 FX 선도 (기업)" and "USD" in m.spot:
        ss["product"], ss["mat"] = "FXFWD", 1.0
        probe = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive"), Leg("USD", 1e8, "pay")], 1.0, "FXFWD")
        fwd = par_client(probe, m).legs[0].notional / 1e8      # 시장 선도환율 (스왑포인트 기준)
        _set_leg("cr_", "KRW", 100 * fwd / 100, fx_end=True)
        _set_leg("cp_", "USD", 100, fx_end=True)
        _set_names("기업 C", "딜러 D")
        ss["h_mode"], ss["fee_loc"], ss["fee_fx"] = LINE, "고객 선도환율 마진", 1.0
    elif name.startswith(("원화 IRS", "달러 OIS")):
        krw = name.startswith("원화")
        if not krw and "USD" not in m.local:   # 엔/원 검토 기준 스냅샷에는 USD 커브가 없다
            mirror_to_hedge()
            return
        ss["product"], ss["mat"] = ("KRWIRS", 5.0) if krw else ("USDOIS", 3.0)
        ss["irs_amt"], ss["irs_dir"], ss["irs_spread"] = (1000.0 if krw else 100.0), IRS_DIRS[0], 0.0
        _set_names("기업 C")
        ss["fee_loc"], ss["fee_bp"] = "고객 다리 running", 5.0
    if ss.get("product") in IRS_CONV:   # 시장 기준이 바뀌어도 고정금리를 그 시장의 파 금리로
        set_irs_par()
    mirror_to_hedge()


def make_irs(product: str) -> Trade:
    """화면 입력으로 원화 IRS·달러 OIS 거래를 만든다 (원금 교환 없음, 자국 통화 담보 커브)."""
    ss = st.session_state
    ccy, freq, dc, _ = IRS_CONV[product]
    unit = UNIT[ccy][0]
    recv_fixed = ss.get("irs_dir", IRS_DIRS[0]) == IRS_DIRS[0]
    n = ss.get("irs_amt", 0.0) * unit
    rate = ss.get("irs_rate", 0.0) / 100
    call = None
    kind, ffreq = "fixed", freq
    if ss.get("call_on"):   # 콜러블 (M31): 은행이 콜 보유. 제로는 연 복리·연 1회 콜
        kind = "zero" if ss.get("call_kind") == "제로" else "fixed"
        ffreq = 1 if kind == "zero" else freq
        cfreq = 1 if kind == "zero" else min(int(ss.get("call_freq", 1)), ffreq)
        call = CallSpec(float(ss.get("call_first", 1.0)), cfreq, "bank")
        if ss.get("call_form") == "예금":   # 예금: 은행이 쿠폰·원금을 낸다 (거래일에 원금을 받음)
            return Trade([Leg(ccy, n, "pay", kind, rate, ffreq, dc, True, "local")], ss.get("mat", 5.0), "IRS",
                         call=call, form="deposit")
    fixed = Leg(ccy, n, "receive" if recv_fixed else "pay", kind, rate, ffreq, dc, False, "local")
    flt = Leg(ccy, n, "pay" if recv_fixed else "receive", "float", ss.get("irs_spread", 0.0) / 1e4,
              freq, dc, False, "local")
    return Trade([fixed, flt] if recv_fixed else [flt, fixed], ss.get("mat", 5.0), "IRS", call=call)


def set_irs_par():
    """고정금리를 시장 파 금리로 채운다 (변동 스프레드 반영)."""
    ss = st.session_state
    if not mat_ok(ss.get("mat")):   # 만기가 범위 밖이면 채우지 않는다 (화면에 오류를 보인다)
        return
    m = get_market(MARKETS[ss["market_src"]])
    ccy = IRS_CONV[ss["product"]][0]
    if ccy not in m.local or ss.get("irs_amt", 0) <= 0:
        return
    tr = make_irs(ss["product"])
    if tr.call is not None and (ccy not in m.swpt or tr.call.first >= tr.maturity):
        return   # 스왑션 변동성이 없거나 콜일이 없으면 그대로 둔다 (계산 버튼에서 오류로 알린다)
    hedge = market_hedge(tr, m, p=store.load_params())
    ss["irs_rate"] = round(next(l for l in hedge.legs if l.kind in ("fixed", "zero")).rate * 100, 4)


def _leg_from_state(prefix: str, direction: str, product: str) -> Leg:
    """화면 입력(session_state)으로 다리를 만든다. 콜백에서 쓴다 (leg_inputs와 같은 규칙)."""
    ss = st.session_state
    ccy = ss[prefix + "ccy"]
    amt = ss[prefix + "amt"] * UNIT[ccy][0]
    if product == "FXFWD":
        return Leg(ccy, amt, direction, rate=0.0, final_exchange=True)
    kind = ss.get(prefix + "kind", "fixed")
    # 화면에 없던 칸(변동일 때 고정금리 칸 등)은 Streamlit이 값을 지운다: 0으로 읽고 시장가로 채우기가 덮어쓴다
    rate = (ss.get(prefix + "rate") or 0.0) / 100 if kind == "fixed" else (ss.get(prefix + "spread") or 0.0) / 1e4
    return Leg(ccy, amt, direction, kind, rate, ss[prefix + "freq"], ss[prefix + "dc"], ss[prefix + "fx_end"])


def set_client_par():
    """고객 거래(라인피 전)를 시장가로: 통화스왑은 은행 수취 다리 금리(스프레드), FX 선도는 KRW 금액."""
    ss = st.session_state
    prod = ss["product"]
    if not mat_ok(ss.get("mat")):
        return
    m = get_market(MARKETS[ss["market_src"]])
    legs = [_leg_from_state("cr_", "receive", prod), _leg_from_state("cp_", "pay", prod)]
    tr = Trade(legs, ss["mat"], prod, nd=nd_on(l.ccy for l in legs))
    par = par_client(tr, m)
    if prod == "FXFWD":
        k = price_leg(par)
        pre = "cr_" if k == 0 else "cp_"
        ss[pre + "amt"] = par.legs[k].notional / UNIT[par.legs[k].ccy][0]
    else:
        leg = par.legs[0]
        if leg.kind == "fixed":
            ss["cr_rate"] = round(leg.rate * 100, 6)
        else:
            ss["cr_spread"] = round(leg.rate * 1e4, 4)


LEG_FIELDS = ("ccy", "amt", "kind", "rate", "spread", "freq", "dc", "fx_end")
LEG_PAIR = {"cr_": "cp_", "cp_": "cr_", "hr_": "hp_", "hp_": "hr_"}
CCY_DC = {"KRW": "ACT/365", "JPY": "ACT/365", "USD": "ACT/360", "BRL": "BUS/252"}   # 통화를 바꿀 때 채우는 일수 계산 관행
# 통화를 바꿀 때 채우는 연 지급 횟수 (통화, 금리 형태): 원화 분기, 달러 SOFR 변동 분기·달러 고정(OIS) 연 1회, 엔(TONA) 연 1회,
# 헤알 고정 반기 (BUS/252 지수 복리, M41)
CCY_FREQ = {("KRW", "fixed"): 4, ("USD", "float"): 4, ("USD", "fixed"): 1, ("JPY", "fixed"): 1, ("JPY", "float"): 1,
            ("BRL", "fixed"): 2}
DAY_COUNTS = ["ACT/365", "ACT/360", "BUS/252"]


def _apply_conv(prefix: str):
    """다리 하나에 그 통화·금리 형태의 시장 관행(일수 계산, 연 지급 횟수)을 채운다."""
    ss = st.session_state
    ccy, kind = ss.get(prefix + "ccy"), ss.get(prefix + "kind", "fixed")
    ss[prefix + "dc"] = CCY_DC.get(ccy, ss.get(prefix + "dc", "ACT/365"))
    ss[prefix + "freq"] = CCY_FREQ.get((ccy, kind), ss.get(prefix + "freq", 1))


def on_leg_kind_change(prefix: str):
    """금리 형태를 바꾸면 지급 횟수를 그 관행으로 (달러는 고정 연 1회, SOFR 변동 분기).
    고객 통화스왑이면 시장 조건으로 다시 채운다 (변동에서 고정으로 바꾸면 고정금리 칸이 0%로 남지 않게)."""
    ss = st.session_state
    _apply_conv(prefix)
    if prefix in ("cr_", "cp_") and ss.get("product") == "CCS" and ss.get("cr_ccy") != ss.get("cp_ccy"):
        fill_market()


def _krw_per_unit(ccy: str, other: str, m, fwd: bool) -> float:
    """통화 1단위의 원화 값. FX 선도(고객 다리)의 기준 통화는 그 만기의 시장 선도환율(가격 통화)을 원화로 바꾼 값,
    가격 통화와 그 밖은 현물 호가 (KRW 쌍이면 원/외화 선도 그대로, USDBRL이면 헤알/달러 선도 x BRLKRW 현물)."""
    ss = st.session_state
    if not fwd or ccy == other or not mat_ok(ss.get("mat")):
        return m.spot_quote[ccy]
    p = other if pair_price(ccy, other) == 1 else ccy
    if p == ccy:
        return m.spot_quote[ccy]
    u = UNIT[ccy][0]
    probe = Trade([Leg(p, u * m.spot_quote[ccy] / m.spot_quote[p], "receive"), Leg(ccy, u, "pay")], ss["mat"], "FXFWD",
                  nd=nd_on((p, ccy)))
    return par_client(probe, m).legs[0].notional / u * m.spot_quote[p]


def sync_notional(src: str):
    """명목 연동: src 다리 명목으로 짝 다리 명목을 채운다 (통화스왑은 현물환율, FX 선도는 시장 선도환율).
    채운 뒤에도 직접 고칠 수 있다. 연동을 끄면 아무것도 하지 않는다."""
    ss = st.session_state
    if not ss.get("leg_link", True) or ss.get("product") not in ("CCS", "FXFWD"):
        return
    if ss["product"] == "FXFWD" and src in ("hr_", "hp_"):   # FX 선도 헤지 직접 입력은 실제 체결 환율이라 연동하지 않는다
        return
    dst = LEG_PAIR[src]
    a, b = ss.get(src + "ccy"), ss.get(dst + "ccy")
    m = get_market(MARKETS[ss["market_src"]])
    if a == b or a not in m.spot_quote or b not in m.spot_quote:
        return
    fwd = ss["product"] == "FXFWD" and src in ("cr_", "cp_")
    if fwd and not mat_ok(ss.get("mat")):   # 만기가 범위 밖이면 선도환율이 없다: 그대로 둔다
        return
    won = ss.get(src + "amt", 0.0) * UNIT[a][0] * _krw_per_unit(a, b, m, fwd)
    ss[dst + "amt"] = round(won / _krw_per_unit(b, a, m, fwd) / UNIT[b][0], 4)


def on_leg_ccy_change(prefix: str):
    """다리 통화를 바꾸면: 금리 형태(USD는 SOFR 변동)와 시장 관행(일수 계산, 지급 횟수)을 채우고,
    짝 다리 명목을 기준으로 이 다리 명목을 다시 환산한다. 통화쌍이 바뀌므로 짝 다리의 관행도 새 시장에 맞춘다."""
    ss = st.session_state
    if prefix in ("cr_", "cp_"):
        clear_counterparties()
        ss["preset"] = None   # 통화가 바뀌면 더 이상 예시 거래가 아니다
    ccy = ss[prefix + "ccy"]
    if ccy in NO_FLOAT:
        ss[prefix + "kind"] = "fixed"
    if ccy in NON_DELIVERABLE:
        ss["nd"] = True
    elif ccy == "USD" and ss.get("product") == "CCS":
        ss[prefix + "kind"] = "float"
    _apply_conv(prefix)
    if ss.get("product") == "CCS":
        _apply_conv(LEG_PAIR[prefix])
    sync_notional(LEG_PAIR[prefix])
    if prefix in ("cr_", "cp_") and ss.get("product") == "CCS" and ss.get("cr_ccy") != ss.get("cp_ccy"):
        fill_market()   # 통화가 바뀌면 옛 금리는 의미가 없다: 새 통화의 시장 조건으로 채운다


def swap_legs(a: str = "cr_", b: str = "cp_"):
    """두 다리의 조건을 맞바꾼다 (은행 수취 ↔ 지급). 고객 방향을 반대로 잘못 넣었을 때."""
    ss = st.session_state
    for f in LEG_FIELDS:
        va, vb = ss.get(a + f), ss.get(b + f)
        for k, v in ((a + f, vb), (b + f, va)):   # 한쪽에 없는 칸(숨은 칸)은 None을 넣지 않고 지운다
            if v is None:
                ss.pop(k, None)
            else:
                ss[k] = v


def _own_par_rate(trade: Trade, idx: int, m) -> float:
    """고정 다리 하나의 자국 통화 시장 금리: 같은 일정·명목의 변동 다리(SOFR·TONA, 스프레드 0)와 가치가 같아지는 고정금리.
    원금 교환은 양쪽이 같아 상쇄된다. 할인은 이 다리의 통화스왑 할인 커브."""
    leg = trade.legs[idx]
    t0 = trade.bumped(idx, -leg.rate)                          # 금리 0인 고정 다리
    legs = list(trade.legs)
    legs[idx] = replace(leg, kind="float", rate=0.0)
    tf = replace(trade, legs=legs)
    return (leg_value_today(tf.legs[idx], tf, m) - leg_value_today(t0.legs[idx], t0, m)) \
        / (leg.sign * leg_annuity_krw(t0.legs[idx], t0, m))


def fill_market():
    """고객 거래(라인피 전)를 시장 조건으로 채운다. 한 다리에 모든 차이를 몰지 않는다.
    통화스왑: 외화 고정 다리는 그 통화의 시장 고정금리(변동 대비 파), 변동 다리는 스프레드 0,
    그 위에서 원화 다리(없으면 은행 수취 다리)를 거래 가치 0으로 푼다 = 시장 통화스왑 금리(베이시스 반영).
    FX 선도: 원화 금액을 시장 선도환율로.
    IRS·OIS: 변동 가산 스프레드 0, 고정금리는 시장 파 금리 (콜러블은 콜 반영 파 금리)."""
    ss = st.session_state
    prod = ss["product"]
    if not mat_ok(ss.get("mat")):
        return
    if prod in IRS_CONV:
        ss["irs_spread"] = 0.0
        set_irs_par()
        return
    if prod != "CCS":
        set_client_par()
        return
    m = get_market(MARKETS[ss["market_src"]])
    pre = ("cr_", "cp_")
    legs = [_leg_from_state("cr_", "receive", prod), _leg_from_state("cp_", "pay", prod)]
    if any(l.ccy not in m.disc for l in legs):
        return
    tr = Trade(legs, ss["mat"], prod, nd=nd_on(l.ccy for l in legs))
    # 푸는 다리: 원화, 없으면 변동 지표 커브가 없는 고정 다리(BRL: 자국 통화 시장 고정금리를 따로 정할 수 없다), 없으면 은행 수취
    no_float = [i for i, l in enumerate(tr.legs) if l.kind == "fixed" and l.ccy not in m.proj]
    solve = next((i for i, l in enumerate(tr.legs) if l.ccy == "KRW"), no_float[0] if no_float else tr.leg("receive"))
    for i, l in enumerate(tr.legs):
        if i != solve and not (l.kind == "fixed" and l.ccy not in m.proj):
            tr = tr.bumped(i, (_own_par_rate(tr, i, m) if l.kind == "fixed" else 0.0) - l.rate)
    for _ in range(20 if leg_is_exp(tr.legs[solve]) else 1):   # BUS/252 지수 복리는 금리에 비선형: 뉴턴 반복
        leg = tr.legs[solve]
        v = trade_value_today(tr, m)
        if abs(v) < 1e-3 and _:
            break
        tr = tr.bumped(solve, -v / (leg.sign * leg_annuity_krw(leg, tr, m)))
    for i, l in enumerate(tr.legs):
        if l.kind == "fixed":
            ss[pre[i] + "rate"] = round(l.rate * 100, 6)
        else:
            ss[pre[i] + "spread"] = round(l.rate * 1e4, 4)


def on_mat_change():
    if not mat_ok(st.session_state.get("mat")):
        return
    if st.session_state.get("product") in IRS_CONV:
        set_irs_par()
    elif st.session_state.get("product") == "FXFWD":   # 선도환율이 만기에 따라 바뀐다: 외화 다리 기준으로 원화 금액을 다시 채운다
        ss = st.session_state   # 기준 통화 다리(가격 통화가 아닌 쪽)를 기준으로
        sync_notional("cp_" if pair_price(ss.get("cr_ccy"), ss.get("cp_ccy")) == 0 else "cr_")


def fx_quote_unit(trade: Trade) -> int:
    """FX 선도 화면 단위 배수: 엔은 100엔당 원, 그 외 1단위 (fx_units)."""
    return fx_units(trade)[0]


def clear_counterparties():
    """상품·통화를 예시에서 바꾸면 예시의 상대방은 더 이상 맞지 않을 수 있다. 비워 두고 거래에 맞게 직접 고르게 한다."""
    for k in ("cl_name", "dl_name", "_preset_cl_name", "_preset_dl_name"):
        st.session_state[k] = None
    st.session_state.pop("_preset_unmatched", None)


def on_product_change():
    """상품을 바꾸면 기본값을 맞춘다. FX 선도는 딜러 라인 헤지, IRS·OIS는 CCP 헤지와 파 금리."""
    ss = st.session_state
    clear_counterparties()
    ss["preset"] = None   # 상품이 바뀌면 더 이상 예시 거래가 아니다
    prod = ss["product"]
    if prod == "FXFWD":
        ss["h_mode"] = LINE
    elif prod in IRS_CONV:
        ccy = IRS_CONV[prod][0]
        ss.setdefault("irs_dir", IRS_DIRS[0])
        ss["irs_amt"] = 1000.0 if ccy == "KRW" else 100.0
        ss.setdefault("irs_spread", 0.0)
        set_irs_par()


def mirror_to_hedge():
    """헤지 직접 입력 칸을 고객 거래의 미러로 채운다 (은행 수취 다리 ↔ 지급 다리)."""
    ss = st.session_state
    for src, dst in (("cp_", "hr_"), ("cr_", "hp_")):
        for f in LEG_FIELDS:
            if src + f in ss:
                ss[dst + f] = ss[src + f]


if "initialized" not in st.session_state:
    st.session_state["initialized"] = True
    st.session_state["market_src"] = list(MARKETS)[0]
    st.session_state["preset"] = "엔/원 30년 CCS (공공기관 A 중개)"
    load_preset()
for _k, _v in {"call_on": False, "call_form": CALL_FORMS[0], "call_kind": CALL_KINDS[0], "call_first": 1.0,
               "call_freq": 1, "irs_amt": 1000.0, "irs_dir": IRS_DIRS[0],
               "irs_rate": 0.0, "irs_spread": 0.0, "fee_bp": 10.0, "fee_fx": 1.0, "mb_side": "없음", "mb_at": 5.0,
               "nd": False}.items():
    st.session_state.setdefault(_k, _v)

# 화면에 그리지 않은 위젯의 session_state는 Streamlit이 지운다 (예: IRS·OIS 화면에서는 두 다리 위젯이 없다).
# 통화스왑으로 돌아왔을 때 입력이 사라지지 않게 다리 입력은 따로 보관했다가 없어졌으면 되돌려 놓는다 (L-012).
_KEEP_PREFIXES = ("cr_", "cp_", "hr_", "hp_", "dl_name")
_keep = st.session_state.setdefault("_leg_keep", {})
for _k, _v in _keep.items():
    st.session_state.setdefault(_k, _v)
_keep.update({_k: _v for _k, _v in st.session_state.items() if _k.startswith(_KEEP_PREFIXES)})


# ---------------------------------------------------------------------------
# 입력 위젯
# ---------------------------------------------------------------------------
def section(n: int, title: str, note: str = ""):
    """입력 카드의 머리글: 번호 원 + 제목 + 작은 설명."""
    st.markdown(f"<div class='sec'><span class='num'>{n}</span>{title}"
                + (f"<span class='note'>{note}</span>" if note else "") + "</div>", unsafe_allow_html=True)


def leg_inputs(prefix: str, title: str, note: str, direction: str, product: str) -> Leg:
    """다리 하나를 두 줄로: (통화, 명목, 금리 형태) / (금리, 지급 횟수, 일수 계산, 원금 교환)."""
    ss = st.session_state
    st.markdown(f"<div class='leg'>{title}<span>{note}</span></div>", unsafe_allow_html=True)
    c = st.columns([1, 1.5, 1.5])
    ccy = c[0].selectbox("통화", CCYS, key=prefix + "ccy", on_change=on_leg_ccy_change, args=(prefix,))
    unit, label = UNIT[ccy]
    amt = c[1].number_input(f"명목 ({label})", key=prefix + "amt", min_value=0.0, step=10.0, format="%.2f",
                            on_change=sync_notional, args=(prefix,))
    c[1].caption(f"= {money_ko(amt * unit, ccy)}")
    if product == "FXFWD":
        return Leg(ccy, amt * unit, direction, rate=0.0, final_exchange=True)
    kinds = ["fixed"] if ccy in NO_FLOAT else ["fixed", "float"]
    if ss.get(prefix + "kind") not in kinds:
        ss[prefix + "kind"] = "fixed"
    kind = c[2].radio("금리 형태", kinds, key=prefix + "kind", horizontal=True,
                      on_change=on_leg_kind_change, args=(prefix,),
                      format_func=lambda k: "고정" if k == "fixed" else FLOAT_INDEX.get(ccy, "") + " 변동")
    d = st.columns([1.5, 1, 1, 1.2], vertical_alignment="bottom")
    if kind == "fixed":
        rate = d[0].number_input("고정금리 (%)", key=prefix + "rate", step=0.01, format="%.4f") / 100
    else:
        rate = d[0].number_input("가산 스프레드 (bp)", key=prefix + "spread", step=1.0, format="%.2f") / 1e4
    freq = d[1].selectbox("연 지급 횟수", [1, 2, 4], key=prefix + "freq")
    if ss.get(prefix + "dc") not in DAY_COUNTS:
        ss[prefix + "dc"] = CCY_DC.get(ccy, "ACT/365")
    dc = d[2].selectbox("일수 계산", DAY_COUNTS, key=prefix + "dc",
                        help="BUS/252: 브라질 영업일/252, 지수 복리 (1 + 금리)^(영업일/252) (헤알 관행)")
    fx_end = d[3].checkbox("만기 원금 교환", key=prefix + "fx_end")
    return Leg(ccy, amt * unit, direction, kind, rate, freq, dc, fx_end)


def irs_inputs(product: str) -> Trade:
    ccy, freq, dc, index = IRS_CONV[product]
    ss = st.session_state
    st.caption(f"고정 vs {index} · 연 {freq}회 지급 · {dc} · 원금 교환 없음 · {ccy} 담보 커브 (CCP 청산 기준). "
               "만기를 바꾸면 고정금리가 그 만기의 시장 파 금리로 다시 채워진다")
    call_on = st.checkbox("콜러블 (은행이 콜 보유)", key="call_on", on_change=set_irs_par,
                          help="헤지 딜러가 최적으로 콜하면 같은 날 고객 거래도 콜한다. 콜러블은 CCP 청산 대상이 아니라 "
                               "헤지는 BTB나 딜러 라인으로 한다")
    deposit = False
    if call_on:
        c = st.columns(4)
        deposit = c[0].radio("고객 형태", CALL_FORMS, key="call_form", on_change=set_irs_par,
                             help="스왑: 고객과 콜러블 스왑. 예금: 고객이 원금을 맡기고 은행이 쿠폰(이표·제로)과 원금을 준다. "
                                  "예금은 파생이 아니라 고객 신용비용이 없고, 받은 원금은 FTP 조달 이익으로 본다") == "예금"
        zero = c[1].radio("쿠폰", CALL_KINDS, key="call_kind", on_change=set_irs_par,
                          help="제로: 연 복리로 쌓아 만기(콜되면 콜일)에 한 번에 지급") == "제로"
        c[2].number_input("콜 금지 기간 (년)", key="call_first", min_value=0.25, step=0.25, on_change=set_irs_par)
        opts = [1] if zero else [f for f in (1, 2, 4) if f <= freq]
        if ss.get("call_freq") not in opts:
            ss["call_freq"] = opts[0]
        c[3].selectbox("연 콜 횟수", opts, key="call_freq", on_change=set_irs_par)
        if ccy not in m.swpt:
            st.warning(f"{ccy} 스왑션 변동성이 없어 콜러블을 계산할 수 없습니다. "
                       + ("관리자에게 블룸버그 받기를 요청하세요." if ccy == "USD"
                          else "관리자에게 원화 스왑션 변동성 등록을 요청하세요."
                          + (" (데이터 폴더에 swaption_vol_KRW.csv: 만기 x 기간, ATM 정규 변동성 bp)" if admin else "")))
        else:
            st.caption("콜 판단·옵션 가치: 시장 스왑션 변동성에 맞춘 금리 모형으로, 헤지 딜러가 유리할 때 콜한다고 보고 푼다. "
                       "콜되면 그 뒤 노출과 라인피는 없다",
                       help=f"1요인 Hull-White를 co-terminal ATM 스왑션 정규 변동성({m.swpt[ccy]['source']})에 맞춰 "
                            "딜러 최적 행사로 푼다. 노출은 기존 시뮬레이션 경로에서 콜되면 0")
    if deposit:
        st.caption("방향: 고객이 원금을 예금하고, 은행이 쿠폰과 원금을 지급")
    else:
        st.radio("방향", IRS_DIRS, key="irs_dir", horizontal=True)
    a, b, c = st.columns(3, vertical_alignment="bottom")
    irs_amt = a.number_input(f"{'예금 원금' if deposit else '명목'} ({UNIT[ccy][1]})", key="irs_amt", min_value=0.0,
                             step=100.0, format="%.2f")
    b.number_input("예금 금리 (%)" if deposit else ("제로 금리 (%)" if call_on and ss.get("call_kind") == "제로"
                                                    else "고정금리 (%)"), key="irs_rate", step=0.0001, format="%.4f",
                   help="만기·스프레드를 바꾸면 시장 파 금리(콜러블은 콜 반영 파 금리)로 다시 채운다. 라인피는 아래에서 따로 넣는다")
    if not deposit:
        c.number_input("가산 스프레드 (bp)", key="irs_spread", step=1.0, format="%.2f", on_change=set_irs_par,
                       help=f"{index}에 더하는 스프레드. 바꾸면 고정금리를 그 스프레드를 반영한 파 금리로 다시 채운다")
    e, f = st.columns([2, 1], vertical_alignment="center")
    e.caption(f"{'예금 원금' if deposit else '명목'} = {money_ko(irs_amt * UNIT[ccy][0], ccy)}")
    f.button("시장가로 채우기", key="irs_fill", on_click=fill_market, icon=":material/auto_fix_high:", width="stretch",
             help="라인피 전 고객 조건을 시장 조건으로: 가산 스프레드 0, 고정금리는 그 만기의 시장 파 금리"
                  "(콜러블은 콜 반영 파 금리). 만기를 바꿔도 자동으로 채운다. 라인피는 3번에서 따로 넣는다")
    return make_irs(product)


def cp_pick(key: str, title: str, names: list, master: dict, vm_note: bool = False) -> Counterparty:
    """마스터에서 이름으로 상대방을 고른다. 등급·PD·위험가중치는 보여 주지 않는다 (관리자가 마스터에서 관리).
    vm_note: 헤지 딜러는 VM 담보 통화·종류를 CSA와 같은 줄에 보인다."""
    name = st.selectbox(title, names, key=key, index=None, placeholder=f"{title} 선택 (필수)")
    if name is None:
        if st.session_state.get("_calc_tried"):   # 계산을 눌렀는데 비어 있으면 칸을 빨갛게
            st.html(f"<style>.st-key-{key} div[role='group'] {{border-color: #d93025 !important; "
                    "box-shadow: 0 0 0 1px #d93025;}</style>")
            st.caption(f":red[{title}을(를) 고르세요]")
        return None
    cp = store.counterparty(master[name])
    vm = ""
    if vm_note and cp.csa.vm:   # VM 담보 통화는 마스터(ISDA CSA 적격담보) 기준
        vm = (f" · VM 담보 {cp.csa.ccy} {'채권' if cp.csa.vm_collateral == 'bond' else '현금'}"
              + (" (CD 커브로 할인)" if cp.csa.ccy == "KRW" else ""))
    st.caption(f"CSA: {master[name]['csa']}" + (" (채권 담보)" if store.vm_collateral(master[name]) == "채권" else "") + vm)
    flags = {"등급 갱신 필요": "옛 등급 체계(세분 전)라 가운데 등급의 PD로 임시 계산합니다. 거래 전 재평가 등급으로 바꾸세요.",
             "32조 구분 확인 필요": "공공기관 위험가중치 구분(별표3 32조)이 확인되지 않아 보수적으로 20%를 씁니다.",
             "외부등급 없음": "외부 신용등급이 없어 무등급 위험가중치를 씁니다.",
             "VM CSA 없음": "VM CSA 없음: 무담보로 계산합니다. 실제로 VM 담보를 주고받는 상대라면 마스터의 CSA를 확인하세요."}
    for tag, msg in flags.items():
        if f"[{tag}]" in name:
            st.warning(f"{title}: {msg}")
    if untradable(cp):   # 부도 등급(PD 100%): 거래불가, 계산 막음 (M25)
        st.error(f"{title}: 거래불가. 부도 등급(D, PD 100%) 상대방이라 라인피를 계산하지 않습니다. 다른 {title}을(를) 고르세요.")
    return cp


# ---------------------------------------------------------------------------
# 차트
# ---------------------------------------------------------------------------
def line_chart(df: pd.DataFrame, y_title: str, stacked: bool = False) -> alt.Chart:
    """df: 년, 구분, 값(억원). 십자선 + 툴팁."""
    domain = list(dict.fromkeys(df["구분"]))
    color = alt.Color("구분:N", scale=alt.Scale(domain=domain, range=SERIES[:len(domain)]),
                      legend=alt.Legend(orient="top", title=None))
    base = alt.Chart(df).encode(x=alt.X("년:Q", title="경과 기간 (년)"))
    if stacked:
        marks = base.mark_area(stroke="#ffffff", strokeWidth=2).encode(
            y=alt.Y("값:Q", title=y_title, stack="zero"), color=color, order=alt.Order("순서:Q"))
    else:
        marks = base.mark_line(strokeWidth=2).encode(y=alt.Y("값:Q", title=y_title), color=color)
    wide = df.pivot_table(index="년", columns="구분", values="값").reset_index()
    hover = alt.selection_point(fields=["년"], nearest=True, on="pointerover", empty=False)
    rule = alt.Chart(wide).mark_rule(color="#8a8984").encode(
        x="년:Q",
        opacity=alt.condition(hover, alt.value(0.6), alt.value(0)),
        tooltip=[alt.Tooltip("년:Q", format=".2f")] + [alt.Tooltip(f"{c}:Q", format=",.1f") for c in domain],
    ).add_params(hover)
    return (marks + rule).properties(height=300)


def profile_df(times, series: dict) -> pd.DataFrame:
    rows = []
    for order, (name, vals) in enumerate(series.items()):
        rows += [{"년": t, "구분": name, "값": v / OKU, "순서": order} for t, v in zip(times, vals)]
    return pd.DataFrame(rows)


def waterfall_chart(wf: list, UL: str, conv) -> alt.Chart:
    """손익 단계 (가로 폭포). 합계 막대는 0에서, 차감 막대는 직전 합계에서 시작한다. 값 라벨은 막대 끝."""
    rows, level = [], 0.0
    for i, (name, v, kind) in enumerate(wf):
        a, b = (0.0, v) if kind == "합계" else (level, level + v)
        if kind == "차감" and v > 0:   # 차감 단계지만 이익인 항목 (예: 조달이익이 큰 FVA)
            kind = "이익"
        level = b
        rows.append({"항목": name.removeprefix("(-) ").removeprefix("= "), "시작": a / OKU, "끝": b / OKU,
                     "값": nz(v / OKU), UL: nz(conv(v)), "구분": kind, "라벨": max(a, b) / OKU})
    df = pd.DataFrame(rows)
    lo, hi = min(0.0, df[["시작", "끝"]].min().min()), max(0.0, df[["시작", "끝"]].max().max())
    pad = (hi - lo) * 0.18 or 1.0
    span = hi - lo
    dec = 0 if span >= 8 else (1 if span >= 0.8 else 2)   # 눈금이 반올림으로 겹치지 않게 (0, 1, 1, 2, 2 ...)
    y = alt.Y("항목:N", sort=None, title=None, axis=alt.Axis(labelLimit=280, ticks=False, domain=False, labelPadding=8))
    x = alt.X("시작:Q", title=None, scale=alt.Scale(domain=[lo - pad * 0.15, hi + pad], nice=False),
              axis=alt.Axis(gridColor="#eef0f3", domain=False, ticks=False, format=f",.{dec}f", labelFlush=True))
    bars = alt.Chart(df).mark_bar(cornerRadius=3, height=18).encode(
        y=y, x=x, x2="끝:Q",
        color=alt.Color("구분:N", scale=alt.Scale(domain=["합계", "차감", "이익"], range=[SERIES[0], "#f2a07b", SERIES[2]]),
                        legend=None),
        tooltip=[alt.Tooltip("항목:N"), alt.Tooltip("값:Q", title="억원", format="+,.2f"),
                 alt.Tooltip(f"{UL}:Q", format="+,.2f")])
    text = alt.Chart(df).mark_text(align="left", dx=6, fontSize=12, color="#3a3f47").encode(
        y=y, x="라벨:Q", text=alt.Text("값:Q", format="+,.2f"))
    zero = alt.Chart(pd.DataFrame({"x": [0.0]})).mark_rule(color="#9aa0a8").encode(x="x:Q")
    return (bars + text + zero).properties(height=32 * len(df) + 10).configure_view(strokeWidth=0)


# ---------------------------------------------------------------------------
# 화면
# ---------------------------------------------------------------------------
st.html("""<style>
[data-testid="stMainBlockContainer"], .block-container {padding-top: 2.4rem; padding-bottom: 4rem; max-width: 1760px;}
[data-testid="stMain"] [data-testid="stVerticalBlock"] {gap: .7rem;}
.app-title {font-size: 1.6rem; font-weight: 700; letter-spacing: -.01em; line-height: 1.3; margin-bottom: .9rem;}
.app-title span {font-size: .88rem; font-weight: 400; color: #6b7280; margin-left: .7rem; letter-spacing: 0;}
.sec {display: flex; align-items: center; gap: .55rem; font-weight: 650; font-size: 1.04rem; margin-bottom: .45rem;}
.sec .num {display: inline-flex; align-items: center; justify-content: center; width: 1.4rem; height: 1.4rem;
           border-radius: 50%; background: #2a78d6; color: #fff; font-size: .78rem; font-weight: 700;}
.sec .note, .res-head span, .blk span {font-weight: 400; font-size: .85rem; color: #6b7280; margin-left: .5rem;}
.leg {font-weight: 600; font-size: .93rem; padding-top: .7rem; margin-top: .2rem; border-top: 1px solid #eceef1;}
.leg span {font-weight: 400; color: #6b7280; margin-left: .45rem; font-size: .85rem;}
.res-head {font-weight: 700; font-size: 1.1rem;}
.blk {font-weight: 650; font-size: .98rem; margin-top: .4rem;}
.empty-msg {color: #5b6270; padding: 1.6rem 0 1rem; line-height: 1.7;}
.fixed-field .lbl {font-size: .875rem; margin-bottom: .3rem;}
.fixed-field .val {border: 1px solid #e3e5e8; border-radius: .5rem; padding: .45rem .75rem; background: #f6f7f9;}
[data-testid="stMetricLabel"] p {color: #5b6270; font-size: .84rem;}
.st-key-hero_top [data-testid="stMetricValue"] {font-size: 1.9rem; font-weight: 700;}
.st-key-hero_top [data-testid="stColumn"]:first-child [data-testid="stMetricValue"] {color: #1d5fae;}
.st-key-hero [data-testid="stMetricDelta"] {font-size: .8rem;}
/* 도움말(?) 아이콘과 캡션이 너무 연하지 않게 */
[data-testid="stTooltipHoverTarget"] svg, [data-testid="stTooltipIcon"] svg {color: #4b5563; opacity: 1;}
[data-testid="stCaptionContainer"] {color: #4b5563;}
/* 계산 후 입력이 바뀌었거나 계산할 수 없는 상태의 이전 결과는 흐리게 */
.st-key-res_stale {opacity: .45; filter: grayscale(.6);}
/* 좁은 화면(1280px 미만)에서는 입력과 결과를 위아래로 쌓는다: 두 열이면 입력칸·결과 숫자가 잘린다 */
@media (max-width: 1279px) {
  [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-res_pane) {flex-direction: column;}
  [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-res_pane) > [data-testid="stColumn"]
    {width: 100% !important; flex: 1 1 100% !important; min-width: 100% !important;}
}
@media (min-width: 1280px) {
  [data-testid="stColumn"]:has(.st-key-res_pane) {align-self: stretch;}
  .st-key-res_pane {position: sticky; top: 3.6rem; max-height: calc(100vh - 4.4rem); overflow-y: auto;
                    overflow-x: hidden; padding-right: .35rem; scrollbar-width: thin;}
}
</style>""")
st.markdown("<div class='app-title'>라인피 계산기<span>장외파생 1건 + 헤지의 E/L·FVA·MVA·KVA와 손익분기 라인피 "
            "(v1, 단독 기준)</span></div>", unsafe_allow_html=True)

ss = st.session_state
admin = ss.get("role") == "admin"
NEW_ROW = "(새 상대방)"
saved_params = store.load_params()


def _admin_secret():
    """비밀값의 관리자 비밀번호. 비밀값 파일이나 키가 없으면 None (st.secrets 접근이 예외를 낼 수 있다)."""
    try:
        pw = st.secrets["admin_password"]
    except Exception:  # noqa: BLE001  FileNotFoundError, KeyError 등
        return None
    return pw if isinstance(pw, str) and pw else None


def do_login():
    typed, secret = ss.get("admin_pw", ""), _admin_secret()
    ss["admin_pw"] = ""
    if secret is None:
        ss["_login_msg"] = ("warning", "관리자 비밀번호가 설정되지 않았습니다. 관리자 로그인을 쓸 수 없습니다.")
    elif hmac.compare_digest(typed.encode("utf-8"), secret.encode("utf-8")):
        ss["role"] = "admin"
        ss["adm_master"] = {k: dict(v) for k, v in store.load_master()[0].items()}
        ss.pop("_login_msg", None)
    else:
        ss["_login_msg"] = ("error", "비밀번호가 맞지 않습니다.")


def do_logout():
    for k in ("role", "adm_master", "_adm_msg"):
        ss.pop(k, None)
    if ss.get("market_src") != list(MARKETS)[0]:   # 일반 사용자는 기본 시장 기준
        ss["market_src"] = list(MARKETS)[0]
        load_preset()


def on_market_change():
    ss["market_src"] = ss["adm_market_src"]
    load_preset()


with st.sidebar:
    if admin:   # 로그아웃은 긴 사이드바 맨 아래가 아니라 위에
        _a, _b = st.columns([1.4, 1], vertical_alignment="center")
        _a.caption("관리자로 로그인했습니다.")
        _b.button("로그아웃", key="adm_logout", on_click=do_logout, width="stretch")
    st.header("시장 데이터")
    if admin:
        st.selectbox("기준", list(MARKETS), index=list(MARKETS).index(ss["market_src"]), key="adm_market_src",
                     on_change=on_market_change,
                     help="바꾸면 선택한 예시 거래를 그 시장 기준(현물환율)으로 다시 불러온다")
    m = get_market(MARKETS[ss["market_src"]])
    if admin:
        st.caption(f"{m.source} · 현물 호가 " + ", ".join(f"{c}KRW {v:,.4f}" for c, v in m.spot_quote.items()
                                                        if c != "KRW")
                   + ("" if m.short_end else " · 1년 미만 상품 없음 (1년물부터 부트스트랩)"))
        if m.missing:
            st.warning(f"스냅샷에서 값을 받지 못한 티커 {len(m.missing)}개: {', '.join(m.missing)}")
    else:
        st.caption(f"시장 기준: {ss['market_src']} · 기준일 {m.as_of}")
    for note in getattr(m, "notes", []):   # 읽을 때 대체한 값 (예: JPYKRW 호가가 없어 교차 환율, M20)
        st.info(note)
    # 시장 데이터 새로 받기는 일반 사용자도 한다 (거래 때마다 최신 시장으로 계산). 기준 선택은 관리자만
    if st.button("블룸버그에서 새로 받기", key="fetch",
                 help="블룸버그 단말이 연결된 PC에서만 된다. 받은 뒤에는 계산을 다시 눌러야 새 시장으로 계산된다"):
        with st.spinner("블룸버그 조회 중 (현재값 + 과거 5년)"):
            try:
                fetch()
                get_market.clear()
                st.success(f"저장: {SNAPSHOT.name}")
            except Exception as e:  # 블룸버그 미접속 등
                st.error(f"실패: {e}")

    draft_params = None   # 관리자가 고치는 중인 은행 파라미터 (저장하기 전에는 계산에 쓰이지 않는다)
    if admin:
        sp = saved_params
        st.header("은행 파라미터")
        st.caption("저장해야 모든 사용자의 계산에 쓰입니다. 저장은 본문 맨 위 '관리자: 거래상대방 마스터와 저장'의 "
                   "[마스터·파라미터 저장] 버튼으로 한다.")
        cap_ratio = st.number_input("CET1 목표비율 (%)", value=round(sp.capital_ratio * 100, 6), min_value=0.0,
                                    step=0.5, key="adm_capital_ratio")
        hurdle = st.number_input("세후 요구수익률 (%)", value=round(sp.hurdle_after_tax * 100, 6), min_value=0.0,
                                 step=0.5, key="adm_hurdle")
        tax = st.number_input("세율 (%)", value=round(sp.tax_rate * 100, 6), min_value=0.0, max_value=99.9, step=0.5,
                              key="adm_tax",
                              help="0% 이상 100% 미만 (요구수익률을 세전으로 환산할 때 1 - 세율로 나눈다)")
        ftp = st.number_input("USD 담보 조달 FTP 스프레드 (bp)", value=round(sp.ftp_spread * 1e4, 6), step=1.0,
                              key="adm_ftp", help="FTP - CSA 담보 이자(SOFR). USD 현금 담보 VM의 FVA에 쓴다")
        ftp_krw = st.number_input("KRW 담보 조달 FTP 스프레드 (bp)", value=round(sp.ftp_spread_krw * 1e4, 6),
                                  step=1.0, key="adm_ftp_krw",
                                  help="KRW FTP - KRW 현금 담보 이자. VM 담보 통화가 KRW인 헤지 상대(CCP 원화 IRS, KRW CSA 양자 딜러)의 VM 조달(FVA)에 쓴다 (확인 필요)")
        kva_sp = st.number_input("KVA 조달 스프레드 alpha (bp)", value=round(sp.kva_funding_spread * 1e4, 6),
                                 step=1.0, key="adm_kva_sp",
                                 help="KVA 조달금리 r(t) = CD(원화 IRS) 커브 선도 + alpha")
        kva_curve = st.radio("KVA 조달금리 기준 커브", ["원화 IRS (CD)", "원화 CCS (USD 담보, 비교용)"],
                             index=0 if sp.kva_funding == "krw_irs" else 1, horizontal=True, key="adm_kva_curve",
                             help="자본이 대체하는 KRW 조달의 기준금리. 원화 IRS(CD)가 확정 방식")
        fba = st.checkbox("받은 담보 조달이익(FBA) 인정", value=sp.recognise_fba, key="adm_fba")
        marginal = st.number_input("BA-CVA 한계계수", value=sp.ba_cva_marginal_factor, min_value=0.0, step=0.05,
                                   key="adm_marginal",
                                   help="은행 CVA 포트폴리오 대비 증분. 완전 분산이면 0.5(rho)")
        im_spread = st.number_input("낸 IM 조달 스프레드 (bp)", value=round(sp.im_funding_spread * 1e4, 6), step=1.0,
                                    key="adm_im_spread")
        bond_h = st.number_input("채권 VM 담보차감률 (%)", value=round(sp.bond_vm_haircut * 100, 6), min_value=0.0,
                                 max_value=99.9, step=0.5, key="adm_bond_haircut",
                                 help="마스터 VM 담보 종류가 채권인 상대(M37)의 SA-CCR 추가 차감률. 0보다 크면 받은 채권만 (1 - h)로 보고 "
                                      "RC = max(h x max(시가, 0) - NICA, 0). 낸 채권은 질권설정이라 차감하지 않는다. 기본 0 = 현금 VM과 같음 "
                                      "(CSA 적격담보 금액에 차감률이 이미 반영). 조달(FVA)은 무담보 상대와 같다")
        op_bic = st.number_input("운영위험 BI 한계계수 BIC (%)", value=round(sp.op_risk_bic * 100, 6), min_value=0.0,
                                 step=1.0, key="adm_op_bic",
                                 help="신 표준방법: 첫날 이익이 영업지수(BI)를 3년간 첫날 이익/3씩 올린다고 보고, "
                                      "추가 운영위험 자본 = BIC x ILM x 첫날 이익/3. 0이면 운영위험 KVA를 넣지 않는다")
        op_ilm = st.number_input("운영위험 내부손실승수 ILM", value=float(sp.op_risk_ilm), min_value=0.0, step=0.1,
                                 key="adm_op_ilm")
        proc_cost = st.number_input("건당 처리 비용 (원)", value=float(sp.processing_cost_krw), min_value=0.0,
                                    step=100_000.0, format="%.0f", key="adm_proc_cost",
                                    help="거래 1건의 처리·관리 비용 (현재가치). 순마진에서 '처리 비용'으로 뺀다")
        brk_cost = st.number_input("Mutual Break 해지·재헤지 비용 (연 bp)", value=round(sp.break_cost_bp, 6), min_value=0.0,
                                   step=0.5, key="adm_break_cost",
                                   help="Mutual Break가 고객 거래나 헤지 거래 한쪽에만 있을 때, N년에 남는 헤지를 풀거나(고객 쪽) "
                                        "남은 기간을 다시 헤지하는(헤지 쪽) 비용. 연 bp x 원화 명목 x 남은 기간 원화 연금계수 (M38)")
        vm_mpor = st.number_input("VM 상대 E/L 마진 기간 (영업일)", value=int(sp.vm_mpor_days), min_value=0, max_value=250,
                                  step=1, key="adm_vm_mpor",
                                  help="VM 담보를 주고받는 상대가 부도 나면 정산까지 이 기간 동안 오른 가치(받은 IM을 넘는 부분)를 "
                                       "잃는다고 보고 E/L에 넣는다 (M40). 0이면 VM 상대 E/L 없음. SA-CCR MPOR과 같은 10영업일이 기본")
        st.header("시뮬레이션")
        n_opts = [2000, 5000, 10000, 20000]
        n_paths = st.select_slider("경로 수", n_opts, value=sp.n_paths if sp.n_paths in n_opts else 10000,
                                   key="adm_n_paths")
        vol_scale = st.number_input("금리 변동성 배수", value=sp.rate_vol_scale, min_value=0.0, step=0.1,
                                    key="adm_vol_scale")
        est_k = (m.hist or {}).get("kappa", {})
        kappa_auto = st.checkbox("금리 평균회귀: 과거 데이터 추정값 사용", value=sp.rate_mean_reversion is None,
                                 key="adm_kappa_auto",
                                 help="스냅샷의 2·5·10·20·30년 금리 변동성 비율로 추정한 통화별 kappa (M26). "
                                      "추정값이 없는 스냅샷이면 0. sigma는 10년 금리 변동성을 유지하도록 다시 맞춘다")
        if kappa_auto:
            st.caption("스냅샷 추정 kappa: " + (", ".join(f"{c} {v:+.3f}" for c, v in est_k.items())
                                                + f" (계산에는 하한 {KAPPA_FLOOR:.0%} 적용)" if est_k
                                                else "없음 (다만기 과거 금리를 받은 스냅샷이 아님) → 0"))
        kappa = None if kappa_auto else st.number_input(
            "금리 평균회귀 (연, 모든 통화)", value=float(sp.rate_mean_reversion or 0.0), step=0.01, key="adm_kappa")
        if kappa is not None and kappa < 0:
            st.warning("음수 평균회귀는 금리 요인이 시간이 갈수록 발산하는 모형입니다. 계산은 그대로 하지만 비현실적인 값일 수 있습니다.")
        draft_params = replace(
            sp, capital_ratio=cap_ratio / 100, hurdle_after_tax=hurdle / 100, tax_rate=tax / 100,
            ftp_spread=ftp / 1e4, ftp_spread_krw=ftp_krw / 1e4, kva_funding_spread=kva_sp / 1e4,
            kva_funding="krw_irs" if kva_curve.startswith("원화 IRS") else "krw_ccs", recognise_fba=fba,
            ba_cva_marginal_factor=marginal, im_funding_spread=im_spread / 1e4, op_risk_bic=op_bic / 100,
            bond_vm_haircut=bond_h / 100,
            op_risk_ilm=op_ilm, processing_cost_krw=proc_cost, break_cost_bp=brk_cost, vm_mpor_days=int(vm_mpor),
            rate_vol_scale=vol_scale,
            rate_mean_reversion=kappa, n_paths=n_paths)

    if not admin:
        st.divider()
        with st.expander("관리자 로그인"):
            st.text_input("관리자 비밀번호", type="password", key="admin_pw")
            st.button("관리자 로그인", on_click=do_login)
            if "_login_msg" in ss:
                kind, text = ss["_login_msg"]
                (st.error if kind == "error" else st.warning)(text)


# ---------------------------------------------------------------------------
# 관리자: 거래상대방 마스터 편집과 저장
# ---------------------------------------------------------------------------
VM_BLANK = "(빈 칸: USD)"


def _blank_row() -> dict:
    return {"name": "", "grade": store.GRADES[0], "pd_pct": 0.0, "csa": store.CSA_KINDS[0], "dealer_line": "N",
            "credit_rw_pct": 100.0, "ba_cva_sector": list(BA_CVA_RW)[0], "vm_ccy": "", "rw_method": store.RW_METHODS[0],
            "sales_eok": "", "vm_collateral": ""}


ADM_FORM_KEYS = ("adm_m_name", "adm_m_grade", "adm_m_csa", "adm_m_pd", "adm_m_rw", "adm_m_sector", "adm_m_dealer",
                 "adm_m_vm", "adm_m_rwm", "adm_m_sales", "adm_m_coll")


def _form_of(row: dict) -> dict:
    """마스터 행을 입력 칸 값으로 (on_pick이 채우는 값과 같다)."""
    return {"adm_m_name": row["name"], "adm_m_grade": row["grade"], "adm_m_csa": row["csa"],
            "adm_m_pd": float(row["pd_pct"]), "adm_m_rw": float(row["credit_rw_pct"]),
            "adm_m_sector": row["ba_cva_sector"], "adm_m_dealer": store.is_dealer(row),
            "adm_m_vm": (row.get("vm_ccy") or "").strip().upper() or VM_BLANK,
            "adm_m_rwm": row.get("rw_method") or store.RW_METHODS[0],
            "adm_m_sales": str(row.get("sales_eok") or ""), "adm_m_coll": store.vm_collateral(row)}


def on_pick():
    pick = ss["adm_m_pick"]
    row = ss["adm_master"].get(pick) if pick != NEW_ROW else None
    ss.update(_form_of(row or _blank_row()))


def unapplied_form() -> str | None:
    """입력 칸에 [추가·수정]으로 초안에 넣지 않은 값이 남아 있으면 그 상대방 이름 (저장 버튼은 초안만 쓴다).
    새 상대방은 이름을 적었는데 초안에 그 이름이 없을 때, 기존 상대방은 칸 값이 초안의 그 행과 다를 때."""
    pick, draft = ss.get("adm_m_pick", NEW_ROW), ss.get("adm_master", {})
    name = (ss.get("adm_m_name") or "").strip()
    row = draft.get(pick) if pick != NEW_ROW else draft.get(name)
    if row is None:
        return name or None
    want = _form_of(row)
    now = {k: ss.get(k) for k in ADM_FORM_KEYS}
    now["adm_m_name"] = name
    return None if now == want else (name or pick)


def on_apply():
    row = {"name": ss["adm_m_name"].strip(), "grade": ss["adm_m_grade"], "pd_pct": ss["adm_m_pd"],
           "csa": ss["adm_m_csa"], "dealer_line": "Y" if ss["adm_m_dealer"] else "N",
           "credit_rw_pct": ss["adm_m_rw"], "ba_cva_sector": ss["adm_m_sector"],
           "vm_ccy": "" if ss["adm_m_vm"] == VM_BLANK else ss["adm_m_vm"], "rw_method": ss["adm_m_rwm"],
           "sales_eok": ss["adm_m_sales"].strip(),
           "vm_collateral": "" if ss["adm_m_coll"] == store.VM_COLLATERALS[0] else ss["adm_m_coll"]}
    why = store.check_row(row)
    if why:
        ss["_adm_msg"] = ("error", why)
        return
    draft = ss["adm_master"]
    pick = ss.get("adm_m_pick", NEW_ROW)
    renamed = pick != NEW_ROW and pick in draft and pick != row["name"]
    if renamed and row["name"] in draft:
        ss["_adm_msg"] = ("error", f"같은 이름의 다른 상대방({row['name']})이 이미 있습니다. 다른 이름을 쓰거나 그 행을 고르세요.")
        return
    # 화면에 없는 열(비고 등)은 고른 행(이름을 바꿨으면 옛 행, 아니면 같은 이름의 행)에서 이어받는다
    prev = draft.get(pick if renamed else row["name"], {})
    if renamed:   # 이름 변경 = 옛 행 교체 (제자리에서 바꾼다)
        ss["adm_master"] = draft = {(row["name"] if k == pick else k): ({**prev, **row} if k == pick else v)
                                    for k, v in draft.items()}
        ss["adm_m_pick"] = row["name"]
        ss["_adm_msg"] = ("success", f"{pick}의 이름을 {row['name']}(으)로 바꿔 마스터 초안에 반영했습니다 (옛 행은 교체). "
                                     "저장해야 계산에 쓰입니다.")
        return
    draft[row["name"]] = {**prev, **row}
    msg = f"{row['name']}을(를) 마스터 초안에 반영했습니다. 저장해야 계산에 쓰입니다."
    if float(row["pd_pct"]) == 0 and not prev:   # 새 행인데 PD를 넣지 않은 것 같다
        msg += " 연 PD가 0%입니다. 등급에 맞는 PD를 넣었는지 확인하세요."
    ss["_adm_msg"] = ("success", msg)


def on_delete():
    pick = ss["adm_m_pick"]
    if pick == NEW_ROW or pick not in ss["adm_master"]:
        ss["_adm_msg"] = ("error", "지울 상대방을 먼저 '수정·삭제할 상대방'에서 고르세요.")
        return
    del ss["adm_master"][pick]
    ss["adm_m_pick"] = NEW_ROW
    on_pick()
    ss["_adm_msg"] = ("success", f"{pick}을(를) 마스터 초안에서 지웠습니다. 저장해야 계산에 쓰입니다 "
                                 "(저장 전에는 '변경 취소'로 되돌릴 수 있습니다).")


def _params_differ(a, b) -> bool:
    """화면 파라미터가 저장본과 다른가. 화면은 % 단위로 반올림해 다시 나누므로 실수는 허용오차로 비교한다."""
    for f in dataclasses.fields(a):
        x, y = getattr(a, f.name), getattr(b, f.name)
        if isinstance(x, float) and isinstance(y, (int, float)) and not isinstance(y, bool):
            if abs(x - y) > 1e-9 * max(1.0, abs(y)):
                return True
        elif x != y:
            return True
    return False


def on_revert():
    ss["adm_master"] = {k: dict(v) for k, v in store.load_master()[0].items()}
    ss["adm_m_pick"] = NEW_ROW
    on_pick()
    ss["_adm_msg"] = ("success", "저장된 마스터로 되돌렸습니다.")


if admin:
    ss.setdefault("adm_master", {k: dict(v) for k, v in store.load_master()[0].items()})
    _dirty = (ss["adm_master"] != {k: dict(v) for k, v in store.load_master()[0].items()}
              or (draft_params is not None and _params_differ(draft_params, saved_params)))
    with st.expander("관리자: 거래상대방 마스터와 저장" + (" (저장하지 않은 변경 있음)" if _dirty else ""),
                     expanded=_dirty or "_adm_msg" in ss):
        draft = ss["adm_master"]
        if "adm_m_name" not in ss:   # 입력 칸의 처음 값 (새 상대방)
            ss["adm_m_pick"] = NEW_ROW
            on_pick()
        st.caption("저장한 마스터가 없으면 가명 샘플 마스터를 씁니다. 여기서 고친 것은 [마스터·파라미터 저장]을 눌러야 계산에 쓰입니다 "
                   "(사이드바의 은행 파라미터·시뮬레이션도 함께 저장). LGD는 60% 고정.")
        st.dataframe(pd.DataFrame([{"이름": r["name"], "등급": r["grade"], "연 PD (%)": float(r["pd_pct"]),
                                    "CSA": r["csa"], "딜러 라인": "예" if store.is_dealer(r) else "아니오",
                                    "RW 방식": r.get("rw_method") or store.RW_METHODS[0],
                                    "신용 위험가중치 (%)": (None if (r.get("rw_method") or "고정") == "IRB"
                                                       else float(r["credit_rw_pct"])),
                                    "매출 (억원)": str(r.get("sales_eok") or ""),
                                    "VM 통화": (r.get("vm_ccy") or "").upper() or "USD",
                                    "VM 담보": store.vm_collateral(r) if r["csa"] != "없음" else "",
                                    "BA-CVA 업종": r["ba_cva_sector"]} for r in draft.values()]),
                     hide_index=True, width="stretch",
                     column_config={"연 PD (%)": st.column_config.NumberColumn(format="%.4f")})
        st.caption("RW 방식이 IRB인 행은 신용 위험가중치를 PD·매출로 계산하므로 표의 신용 위험가중치 칸은 비어 있습니다.")
        if ss.get("adm_m_pick") not in [NEW_ROW, *draft]:
            ss["adm_m_pick"] = NEW_ROW
        st.selectbox("수정·삭제할 상대방", [NEW_ROW, *draft], key="adm_m_pick", on_change=on_pick,
                     help="기존 상대방을 고르면 아래 칸에 값이 채워집니다. 같은 이름으로 `추가·수정`하면 덮어씁니다")
        c1, c2, c3 = st.columns(3)
        c1.text_input("이름", key="adm_m_name")
        c2.selectbox("등급", store.GRADES, key="adm_m_grade")
        c3.selectbox("CSA", store.CSA_KINDS, key="adm_m_csa")
        c1.number_input("연 PD (%)", key="adm_m_pd", min_value=0.0, max_value=100.0, step=0.01, format="%.4f")
        c2.number_input("신용 위험가중치 (%)", key="adm_m_rw", min_value=0.0, step=10.0,
                        disabled=ss.get("adm_m_rwm") == "IRB",
                        help="표준방법. 예: 공공기관은 결손보전 기관 0%(별표3 32.가), 그 외 20~50%(32.나·다), "
                             "은행·동등 증권사 A등급 30%·BBB 50%, 기업 무등급 100%")
        c3.selectbox("BA-CVA 업종", list(BA_CVA_RW), key="adm_m_sector")
        d1, d2, d3 = st.columns(3)
        d1.selectbox("RW 방식", store.RW_METHODS, key="adm_m_rwm",
                     help="고정: 위 신용 위험가중치 칸 값. IRB: 기본내부등급법으로 PD·매출에서 계산 (위 칸은 쓰지 않음)")
        d2.text_input("매출 (억원, 빈 칸 가능)", key="adm_m_sales", help="IRB 중소기업 상관계수 조정에 쓴다. 천 단위 쉼표 가능")
        d3.selectbox("VM 담보 통화", [VM_BLANK, *store.VM_CCYS], key="adm_m_vm",
                     help="ISDA CSA 적격담보 통화. 빈 칸이면 USD (FVA 조달 스프레드 선택에 쓴다)")
        e1, _e2, _e3 = st.columns(3)
        e1.selectbox("VM 담보 종류", store.VM_COLLATERALS, key="adm_m_coll",
                     help="ISDA CSA 적격담보 종류. 채권이면 신용(SA-CCR·CVA)은 담보로 인정하고(관리자 차감률), 조달(FVA)은 "
                          "무담보와 같다(받은 채권은 레포 조달 불가, M37). "
                          "CSA가 VM 또는 VM+IM일 때만. 현금은 빈 칸으로 저장")
        st.checkbox("딜러 라인 (헤지 딜러로 쓴다)", key="adm_m_dealer")
        b1, b2, b3, b4 = st.columns([1, 1, 1, 1.4])
        b1.button("추가·수정", key="adm_m_apply", on_click=on_apply, icon=":material/edit:", width="stretch")
        b2.button("삭제", key="adm_m_delete", on_click=on_delete, icon=":material/delete:", width="stretch",
                  help="고른 상대방을 초안에서 지운다. 저장 전에는 '변경 취소'로 되돌릴 수 있다")
        b3.button("변경 취소", key="adm_m_revert", on_click=on_revert, icon=":material/undo:", width="stretch",
                  help="저장하지 않은 마스터 변경을 모두 버리고 저장된 마스터로 되돌린다")
        save_clicked = b4.button("마스터·파라미터 저장", key="adm_save", type="primary", icon=":material/save:",
                                 width="stretch", help="이 마스터와 사이드바의 은행 파라미터·시뮬레이션을 함께 저장한다")
        _pending = unapplied_form()
        if _pending:
            st.caption(f":orange[입력 칸의 {_pending} 값이 아직 초안에 없습니다. [추가·수정]을 눌러야 저장에 들어갑니다.]")
        if _dirty:
            st.caption(":orange[저장하지 않은 변경이 있습니다 (마스터 또는 사이드바 파라미터). 저장해야 계산에 쓰입니다.]")
        if "_adm_msg" in ss:
            kind, text = ss.pop("_adm_msg")
            (st.error if kind == "error" else st.success)(text)
        if save_clicked:
            errs = draft_params.problems()
            if not draft:
                errs.append("마스터에 상대방이 하나 이상 있어야 함")
            if _pending:   # 칸에만 적고 [추가·수정]을 누르지 않은 채 저장하면 그 입력이 조용히 빠진다
                errs.append(f"입력 칸의 {_pending} 값을 초안에 넣지 않았음. 먼저 [추가·수정]을 누르세요 "
                            "(버리려면 '수정·삭제할 상대방'을 다시 고르면 칸이 초안 값으로 돌아갑니다)")
            if errs:
                st.error("저장하지 않았습니다: " + " / ".join(errs))
            else:
                try:
                    store.save_params(draft_params)
                    kept = store.save_master(draft)
                    st.success("저장했습니다. 지금부터 모든 사용자의 계산에 쓰입니다. 직전 저장본은 백업 파일로 남겼습니다.")
                    if kept:
                        st.warning(f"읽지 못한 행 {kept}개는 지우지 않고 파일에 원문 그대로 남겨 두었습니다 (위 경고의 행). "
                                   "엑셀 등으로 고친 뒤 다시 읽으세요.")
                except OSError as e:
                    st.error(f"저장하지 못했습니다: {e}")

# 계산에 쓰는 값은 저장된 것만 (저장하지 않은 관리자 변경은 쓰지 않는다). 저장 직후에도 맞게 여기서 다시 읽는다
params = store.load_params()
master, bad_rows, _from_file = store.load_master()
# 예시의 상대방은 가명이다. 저장된(실) 마스터에 그 이름이 없으면 샘플 행을 끼워 넣지 않고 비워 두어 직접 고르게 한다 (L-050)
_unmatched = [ss[_k] for _k in ("cl_name", "dl_name")
              if ss.get(_k) and ss[_k] not in master and ss.get("_preset_" + _k) == ss[_k]]
for _k in ("cl_name", "dl_name"):
    if ss.get(_k) in _unmatched:
        ss[_k] = None
if _unmatched:
    ss["_preset_unmatched"] = _unmatched
if bad_rows:
    st.warning("거래상대방 마스터에서 읽지 못한 행이 있습니다: " + "; ".join(bad_rows))


def validate() -> list[str]:
    errs = params.problems()
    if not mat_ok(mat):   # 범위 밖이면 다른 검사(콜일 등)는 만기에 기대므로 여기서 멈춘다
        return errs + [f"만기는 {MAT_MIN:g}~{MAT_MAX:g}년이어야 합니다 (지금 {mat:g}년). '1. 고객 거래'에서 만기를 고치세요"]
    if client is None:
        errs.append("고객을 고르지 않았습니다. '2. 상대방과 헤지'에서 거래의 고객을 고르세요")
    if dealer is None:
        errs.append("헤지 딜러를 고르지 않았습니다. '2. 상대방과 헤지'에서 거래의 헤지 딜러를 고르세요")
    if client is not None and dealer is not None and client.name == dealer.name:
        errs.append("고객과 헤지 딜러가 같은 상대방입니다. 은행간 BTB는 고객과 다른 딜러로 헤지하세요")
    if mutual_break is not None and mutual_break.at >= mat:
        errs.append(f"Mutual Break 시점({mutual_break.at:g}년)이 만기({mat:g}년)보다 빨라야 합니다. "
                    "'2. 상대방과 헤지'에서 시점을 고치세요")
    for who, cp in (("고객", client), ("헤지 딜러", dealer)):
        if cp is not None and untradable(cp):
            errs.append(f"{who} 거래불가: 부도 등급(PD 100%) 상대방 ({cp.name})이라 계산하지 않습니다. 다른 {who}을(를) 고르세요")
    trades = [client_trade] + ([hedge_trade] if hedge_trade else [])
    if client_trade.call is not None:
        ccy_c = client_trade.legs[0].ccy
        if ccy_c not in m.swpt:
            why = [n for n in getattr(m, "notes", []) if "스왑션 변동성 없이" in n]   # 파일이 깨졌을 때의 사유 (L-106)
            errs.append(f"{ccy_c} 스왑션 변동성이 없어 콜러블을 계산할 수 없음" + (f" ({' / '.join(why)})" if why else ""))
        if client_trade.call.first >= client_trade.maturity:
            errs.append(f"콜 금지 기간({client_trade.call.first:g}년)이 만기({client_trade.maturity:g}년) 이상이라 콜일이 없습니다. "
                        "콜 금지 기간을 만기보다 짧게 넣으세요")
        elif len(cl.call_times(client_trade, m)[0]) == 0:
            errs.append("콜 금지 기간 뒤 콜 가능한 지급일이 없음 (콜 주기·콜 금지 기간을 확인하세요)")
    if hedge_trade and (hedge_trade.currencies != client_trade.currencies or hedge_trade.product != client_trade.product):
        errs.append("직접 입력 헤지의 상품·통화 쌍이 고객 거래와 다름: 같은 상품, 같은 두 통화여야 헤지가 고객 위험을 상쇄함 "
                    f"(고객 {'/'.join(sorted(client_trade.currencies))}, 헤지 {'/'.join(sorted(hedge_trade.currencies))})")
    for tr in trades:
        where = "'1. 고객 거래'" if tr is client_trade else "'2. 상대방과 헤지'의 직접 입력 헤지"
        if tr.product != "IRS" and tr.legs[0].ccy == tr.legs[1].ccy:
            errs.append(f"통화스왑·FX 선도는 두 다리 통화가 달라야 합니다. {where}에서 한 다리의 통화를 바꾸세요")
        if any(l.notional <= 0 for l in tr.legs):
            errs.append(f"명목이 0입니다. {where}에서 명목을 0보다 크게 넣으세요")
        if tr.form == "deposit":
            continue
        if any(l.ccy not in (m.local if l.discount == "local" else m.disc) for l in tr.legs):
            errs.append(f"선택한 시장 데이터({m.source})에 이 통화의 커브가 없습니다. 다른 통화를 고르거나 관리자에게 문의하세요")
        if tr.product == "FXFWD" and not ({"KRW", "USD"} & tr.currencies):
            errs.append(f"FX 선도는 한 다리가 KRW 또는 USD여야 합니다. {where}에서 한 다리의 통화를 바꾸세요")
    return sorted(set(errs))


def size_warnings(trades: list, fee_bp_in: float) -> list[str]:
    """이상한 크기의 입력(단위를 틀렸을 가능성)에 대한 경고 문장. 문턱은 정상 입력이 걸리지 않게 넉넉히 잡았다."""
    out = []
    big = {"KRW": 30_000e8, "USD": 2_000e6, "JPY": 3_000e8, "BRL": 10_000e6}   # 원화 3조, 2십억 달러, 3천억 엔, 100억 헤알
    for tr in trades:
        for l in tr.legs:
            if l.notional > big[l.ccy]:
                out.append(f"{l.ccy} 명목이 {money_ko(l.notional, l.ccy)}으로 매우 큽니다. "
                           f"칸의 단위({UNIT[l.ccy][1]})가 맞는지 확인하고, 아니면 값을 고치세요.")
            if tr.product != "FXFWD" and l.kind == "fixed" and l.rate != 0 and not 0.0005 <= l.rate <= 0.15:
                out.append(f"{l.ccy} 고정금리가 {l.rate * 100:.4f}%입니다. 금리 칸은 % 단위입니다 "
                           "(4.03% = 4.03). 소수(0.0403)나 bp로 넣지 않았는지 확인하세요.")
    if fee_bp_in > 100:
        out.append(f"라인피가 연 {fee_bp_in:,.0f}bp ({fee_bp_in / 100:.1f}%)입니다. 라인피 칸은 bp 단위입니다 "
                   "(0.1% = 10). 맞는 값이면 그대로 계산해도 됩니다.")
    return list(dict.fromkeys(out))


def _callable_gap(trade: Trade) -> tuple[float, float]:
    """콜러블 고객 거래의 (시장가 대비 차이, 콜 반영 가치). 계산이 무거워 입력이 같으면 다시 쓰지 않는다.

    차이와 가치를 같은 저장 파라미터(params)로 푼다 (L-111). 키에 파라미터와 스왑션 파일 수정 시각이 들어간다.
    """
    key = repr((trade, m.source, m.as_of, params, swaption_mtimes()))
    cache = st.session_state.setdefault("_callable_gap", {})
    if key not in cache:
        cache.clear()
        cache[key] = (market_gap(trade, m, params), cl.client_value_today(trade, m, params))
    return cache[key]


def input_signature() -> str:
    """결과가 지금 입력으로 계산한 것인지 확인하는 서명."""
    snap = SNAPSHOT.stat().st_mtime if SNAPSHOT.exists() else 0.0   # 블룸버그에서 새로 받으면 바뀐다
    return repr((st.session_state["market_src"], m.as_of, snap, swaption_mtimes(), client_trade, hedge_kind, hedge_trade, client, dealer,
                 loc_key, fee_in, upfront, params, mutual_break))


# 왼쪽: 입력, 오른쪽: 결과 (넓은 화면에서는 결과가 스크롤을 따라온다)
left, right = st.columns([10, 11], gap="large")

with left:
    st.selectbox("예시 불러오기", PRESETS, key="preset", on_change=load_preset,
                 placeholder="직접 입력 중 (예시를 고르면 거래 조건을 채운다)")
    if "_preset_msg" in ss:
        st.warning(ss.pop("_preset_msg"))
    # 예시의 가명 상대방 안내: 고객(과 필요하면 헤지 딜러)을 고르면 숨긴다
    if ss.get("_preset_unmatched") and (ss.get("cl_name") is None
                                         or (ss.get("dl_name") is None and ss.get("product") not in IRS_CONV)):
        st.info("예시의 상대방(" + ", ".join(ss["_preset_unmatched"]) + ")은 가명이라 저장된 마스터에 없습니다. "
                "'2. 상대방과 헤지'에서 이 거래의 고객과 헤지 딜러를 직접 고르세요.")

    # ---- 1. 고객 거래 ----
    with st.container(border=True):
        section(1, "고객 거래", "은행 기준")
        c1, c2 = st.columns([3, 1])
        product = c1.radio("상품", list(PRODUCTS), key="product", format_func=PRODUCTS.get, horizontal=True,
                           on_change=on_product_change)
        mat = c2.number_input("만기 (년)", key="mat", step=0.25, on_change=on_mat_change,
                              help="0.25~30년. 시작일(T+2, 원화 IRS T+1) + 만기. 30년 초과는 커브 자료가 없어 막는다")
        if not mat_ok(mat):
            st.error(f"만기는 {MAT_MIN:g}~{MAT_MAX:g}년으로 넣으세요 (지금 {mat:g}년). 이대로는 계산하지 않습니다.")
        is_irs = product in IRS_CONV
        if is_irs:
            client_trade = irs_inputs(product)
        else:
            ss.setdefault("leg_link", True)
            t1, t2, t3 = st.columns([1.7, 1, 1.15], vertical_alignment="center")
            t1.toggle("명목 연동 (" + ("시장 선도환율" if product == "FXFWD" else "현물환율") + ")", key="leg_link",
                      help="한쪽 다리 명목이나 통화를 바꾸면 다른 다리 명목을 "
                           + ("그 만기의 시장 선도환율로" if product == "FXFWD" else "현물 호가로")
                           + " 채운다. 채운 뒤에도 직접 고칠 수 있다")
            t2.button("방향 바꾸기", on_click=swap_legs, icon=":material/swap_vert:", width="stretch",
                      help="은행 수취 다리와 지급 다리를 맞바꾼다")
            t3.button("시장가로 채우기", on_click=fill_market, icon=":material/auto_fix_high:", width="stretch",
                      help="라인피 전 고객 조건을 시장 조건으로: 외화 고정 다리는 그 통화의 시장 고정금리(SOFR·TONA 대비), "
                           "변동 다리는 스프레드 0, 원화 다리는 시장 통화스왑 금리(베이시스 반영)로 채운다. "
                           "FX 선도는 원화 금액을 시장 선도환율로. 통화나 금리 형태를 바꾸면 자동으로 채운다. 라인피는 3번에서 따로 넣는다")
            _fx = [c for c in (ss.get("cr_ccy"), ss.get("cp_ccy")) if c in m.spot_quote and c != "KRW"]
            if _fx:
                st.caption("현물 호가 " + ", ".join(f"1 {c} = {m.spot_quote[c]:,.4f}원" for c in dict.fromkeys(_fx)))
            leg_r = leg_inputs("cr_", "은행 수취 다리", "고객이 지급", "receive", product)
            leg_p = leg_inputs("cp_", "은행 지급 다리", "고객이 수취", "pay", product)
            forced = sorted(NON_DELIVERABLE & {leg_r.ccy, leg_p.ccy})
            if forced:
                ss["nd"] = True
            nd = st.checkbox("ND (USD 차액결제)", key="nd", disabled=bool(forced),
                             help="USD가 아닌 다리의 현금흐름을 결제일 2영업일 전 고정 환율로 USD로 바꿔 차액만 USD로 주고받는다 (M42). "
                                  + (f"{'·'.join(forced)}는 인도 불가 통화라 항상 ND" if forced else ""))
            client_trade = Trade([leg_r, leg_p], mat, product, nd=nd)
            if product == "FXFWD" and not ({"KRW", "USD"} & {leg_r.ccy, leg_p.ccy}):
                st.warning("FX 선도는 한 다리가 KRW 또는 USD여야 합니다. 한 다리의 통화를 바꾸세요. 이대로는 계산하지 않습니다.")
        if product == "CCS" and leg_r.ccy != leg_p.ccy and all(l.ccy in m.spot for l in (leg_r, leg_p)) \
                and leg_r.notional > 0 and leg_p.notional > 0:
            implied = (leg_r.notional * m.spot_quote[leg_r.ccy]) / (leg_p.notional * m.spot_quote[leg_p.ccy]) - 1
            if abs(implied) > 0.005:
                st.warning(f"두 다리 명목의 원화 환산액이 {implied:+.1%} 다릅니다 (현물환율 기준). "
                           "거래일 원금 교환 차액은 현물 결제로 보고 계산에서 제외합니다.")

    # ---- 2. 상대방과 헤지 ----
    with st.container(border=True):
        section(2, "상대방과 헤지")
        # 고객: 딜러 라인 상대도 고를 수 있다 (은행간 BTB). 기업·공공 등 일반 고객을 앞에 둔다
        cl_names = ([n for n, r in master.items() if not store.is_dealer(r)]
                    + [n for n, r in master.items() if store.is_dealer(r)])
        if not cl_names:
            st.error("거래상대방 마스터가 비어 있습니다. 관리자에게 마스터 등록을 요청하세요.")
            st.stop()
        if ss.get("cl_name") not in cl_names:
            ss["cl_name"] = None
        if is_irs:
            _hedges = CALL_HEDGES if client_trade.call is not None else IRS_HEDGES
            if st.session_state.get("irs_hedge") not in _hedges:
                st.session_state["irs_hedge"] = list(_hedges)[0]
            irs_hedge = st.radio("헤지 상대", list(_hedges), key="irs_hedge", horizontal=True,
                                 help="CCP: 청산 Par 헤지. BTB: 딜러와 고객 거래와 같은 조건(비표준 일정·오프마켓 등 청산 불가 거래). "
                                      "딜러 라인: 딜러와 양자 Par 헤지")
            hedge_kind = {**IRS_HEDGES, **CALL_HEDGES}[irs_hedge]
            if client_trade.call is not None:
                st.caption("콜러블은 CCP 청산 대상이 아니라 BTB나 딜러 라인으로 헤지한다 (콜을 끄면 CCP를 다시 고를 수 있다)")
        else:
            h_mode = st.radio("헤지 거래", list(HEDGE_MODES), key="h_mode", horizontal=True,
                              on_change=lambda: mirror_to_hedge() if st.session_state["h_mode"] == DIRECT else None,
                              help="BTB: 헤지가 고객 거래와 같은 조건(넘어온 오프마켓 포함, 라인피 제외). 오프마켓만큼 거래일에 VM 지급. "
                                   "딜러 라인: 딜러와 Par(거래일 가치 0)로 포지션만 막음. 직접 입력: BTB 헤지의 실제 조건")
            hedge_kind = HEDGE_MODES[h_mode]
        a, b = st.columns(2)
        with a:
            client = cp_pick("cl_name", "고객", cl_names, master, vm_note=True)
            if client is not None and store.is_dealer(master[ss["cl_name"]]):
                st.caption("은행간 거래: 딜러 라인 상대를 고객으로 계산한다 (마스터의 CSA·VM·IM 조건 그대로)")
        with b:
            if hedge_kind == "ccp":
                st.markdown(f"<div class='fixed-field'><div class='lbl'>헤지 상대</div><div class='val'>{CCP_NAME}</div></div>",
                            unsafe_allow_html=True)
                st.caption(f"VM {IRS_CONV[product][0]} 현금 일일 정산, IM 은행 일방 납부(5영업일 99% VaR 근사), "
                           "SA-CCR MPOR 10영업일(별표3 296.사)")
                dealer = Counterparty(CCP_NAME, CCP_RW, 0.0, 0.0, 0.6,
                                      CSA(vm=True, im=False, reg_mpor_days=CCP_REG_MPOR_DAYS, ccy=IRS_CONV[product][0],
                                          ccp=True), interbank=True)
            else:
                dl_names = [n for n, r in master.items() if store.is_dealer(r)]
                if not dl_names:
                    st.error("거래상대방 마스터에 헤지 딜러(딜러 라인)가 없습니다. 관리자에게 마스터 등록을 요청하세요.")
                    st.stop()
                if ss.get("dl_name") not in dl_names:
                    ss["dl_name"] = None
                dealer = cp_pick("dl_name", "헤지 딜러", dl_names, master, vm_note=True)
        st.caption({"ccp": "헤지는 CCP 청산 Par 거래. 계산 시 미러 거래의 고정금리를 조정해 거래일 가치 0으로 만든다.",
                    "btb": "헤지는 고객 거래와 같은 조건(라인피 제외)의 딜러 양자 거래. 넘어온 오프마켓만큼 거래일에 VM 지급.",
                    "line": "헤지는 딜러와 양자 Par 거래. 계산 시 미러 거래의 금리(FX 선도는 KRW 금액)를 조정해 거래일 가치 0으로 "
                            "만든다. 고객 거래는 라인피만큼만 오프마켓이라는 전제.",
                    "direct": "헤지 딜러와의 실제 조건. 고객 거래와 다른 금리·명목의 차이가 곧 라인피가 된다."}[hedge_kind])
        is_fx = product == "FXFWD"
        hedge_trade = None
        if hedge_kind == "direct":
            st.button("고객 거래의 미러로 다시 채우기", on_click=mirror_to_hedge)
            if product == "CCS" and ss.get("leg_link", True):
                st.caption("헤지 다리도 명목 연동(현물환율)이 켜져 있다 (1번의 명목 연동을 따른다)")
            h_r = leg_inputs("hr_", "헤지 수취 다리", "딜러가 지급", "receive", product)
            h_p = leg_inputs("hp_", "헤지 지급 다리", "딜러가 수취", "pay", product)
            hedge_trade = Trade([h_r, h_p], mat, product, nd=client_trade.nd or bool(NON_DELIVERABLE & {h_r.ccy, h_p.ccy}))
        # Mutual Break (M38): N년 1회, 무조건 실행. 콜러블에는 붙이지 않는다. CCP 청산 거래에는 조항이 없다
        mutual_break = None
        if client_trade.call is not None:
            ss["mb_side"] = "없음"
            st.caption("콜러블에는 Mutual Break를 붙이지 않는다")
        else:
            _mb_opts = ["없음", "고객 거래"] if hedge_kind == "ccp" else list(MB_SIDES)
            if ss.get("mb_side") not in _mb_opts:
                ss["mb_side"] = "없음"
            c1, c2 = st.columns([2.2, 1])
            mb_label = c1.radio("Mutual Break", _mb_opts, key="mb_side", horizontal=True,
                                help="N년 시점에 양쪽 누구나 시장가(MTM)로 정산하고 끝낼 수 있는 조항. 무조건 실행으로 보고 "
                                     "그 뒤 익스포저·조달·자본을 0으로 계산한다. 자본은 break를 인정하지 않아 정산 전까지 원래 만기로 "
                                     "계산한다. 정산가에 남은 라인피 가치가 들어 있어 첫날 이익은 바뀌지 않는다 (M38)")
            if MB_SIDES[mb_label]:
                mb_at = c2.number_input("시점 N (년)", key="mb_at", min_value=0.25, step=1.0,
                                        help="정산일은 N년 이후 첫 지급일 (FX 선도는 N년)")
                mutual_break = MutualBreak(float(mb_at), MB_SIDES[mb_label])
                st.caption({"client": "N년에 고객과 정산하고 남은 헤지는 해지한다",
                            "hedge": "N년에 헤지만 정산하고 남은 기간은 같은 조건으로 다시 헤지한다고 본다",
                            "both": "N년에 고객·헤지 모두 정산한다 (남는 거래 없음)"}[mutual_break.side]
                           + (f" (해지·재헤지 비용 연 {params.break_cost_bp:g}bp, 관리자 파라미터)"
                              if mutual_break.side != "both" else "") + ".")

    # ---- 3. 라인피 ----
    with st.container(border=True):
        section(3, "라인피")
        RUN_C, RUN_H = ("고객 선도환율 마진", "헤지 선도환율 마진") if is_fx else ("고객 다리 running", "헤지 다리 running")
        fee_opts = {"btb": [RUN_C, RUN_H, "upfront"], "line": [RUN_C], "ccp": [RUN_C],
                    "direct": [RUN_C, RUN_H]}[hedge_kind]
        if client_trade.call is not None:   # 콜러블: 고객 다리 running만 (콜되면 라인피도 멈춘다)
            fee_opts = [RUN_C]
        c1, c2, c3 = st.columns([1.15, 1, 1])
        if st.session_state.get("fee_loc") not in fee_opts:
            st.session_state["fee_loc"] = fee_opts[0]
        fee_loc = c1.radio("손익분기 조정 다리" if hedge_kind == "direct" else "라인피 받는 방법", fee_opts, key="fee_loc",
                           help="고객 다리: 고객 조건에 가산(무담보 익스포저 증가). 헤지 다리: 딜러 조건에서 차감(낼 VM 감소)")
        fee_in = 0.0
        if hedge_kind != "direct" and fee_loc != "upfront":
            if is_fx:
                qu_in, ul_in, _, dp_in = fx_units(client_trade)
                fee_in = c2.number_input(f"라인피 ({ul_in})", key="fee_fx", step=0.1 if dp_in == 2 else 0.001,
                                         format=f"%.{dp_in}f", help="선도환율 마진") / qu_in
            else:
                fee_in = c2.number_input("라인피 (연 bp)", key="fee_bp", step=1.0, help="해당 다리 명목 기준")
        upfront = 0.0
        if hedge_kind in ("btb", "direct"):
            upfront = c3.number_input("upfront 수취 (억원)", key="upfront_oku", step=1.0,
                                      help="BTB에서 거래일에 현금으로 주고받는 수수료. 음수 = 지급")
        loc_key = {RUN_C: "client", RUN_H: "hedge", "upfront": "upfront"}[fee_loc]

        # 시장가 대비 차이 (라인피 전). 딜러 라인·CCP는 고객 거래가 라인피만큼만 오프마켓이라는 전제
        FXU = fx_units(client_trade) if is_fx else None
        QU = FXU[0] if is_fx else 1
        GAP_UNIT = FXU[1] if is_fx else "bp"
        for _w in size_warnings([client_trade] + ([hedge_trade] if hedge_trade else []),
                                fee_in if (hedge_kind != "direct" and not is_fx and fee_loc != "upfront") else 0.0):
            st.warning(_w)
        if not validate():
            gap = (_callable_gap(client_trade)[0] if client_trade.call is not None else market_gap(client_trade, m)) \
                * (QU if is_fx else 1e4)
            gap_txt_now = (f"{nz(gap, FXU[3]):+,.{FXU[3]}f}{FXU[2]}" if is_fx else f"{nz(gap):+,.2f}bp")
            if hedge_kind in ("line", "ccp"):
                tol = 0.05 if is_fx else 0.1
                if abs(gap) > tol:
                    st.warning(f"라인피를 넣기 전 고객 조건이 시장가와 {gap_txt_now} 다릅니다 (양수 = 은행 유리, {GAP_UNIT}). "
                               "이 차이도 첫날 이익(라인피)에 더해집니다. 의도한 게 아니면 시장가로 맞추세요"
                               + ("" if is_irs else ". 넘어온 오프마켓이 있는 거래라면 BTB를 선택하세요") + ".")
                    st.button("고객 조건을 시장가로", on_click=set_irs_par if is_irs else set_client_par)
                else:
                    st.caption(f"고객 조건(라인피 전)은 시장가입니다 (차이 {gap_txt_now}).")
            elif hedge_kind == "btb":
                _v_off = (_callable_gap(client_trade)[1] if client_trade.call is not None
                          else trade_value_today(client_trade, m))
                st.caption(f"넘어온 오프마켓 (라인피 전, 은행 기준): {nz(_v_off / OKU, 1):+,.1f}억원 "
                           f"= 고객 다리 {gap_txt_now}")

    st.caption("계산할 상대방: 고객 " + (client.name if client else "(고르지 않음)") + ", 헤지 "
               + (dealer.name if dealer else "(고르지 않음)") + ". 거래와 맞는지 확인하고 계산하세요.")
    calc_errs = None   # 계산을 눌렀는데 막힌 이유 (오른쪽 결과 영역 맨 위에 한 번만 보인다)
    if st.button("계산", type="primary", width="stretch", on_click=lambda: st.session_state.update(_calc_tried=True)):
        errs = validate()
        if errs:
            calc_errs = errs
            st.caption(":red[계산하지 못했습니다. 결과 영역 맨 위의 안내를 확인하세요.]")
        else:
            ss.pop("_calc_tried", None)
            sig = input_signature()
            hedge_used = market_hedge(client_trade, m, dealer, params) if hedge_kind in ("line", "ccp") else hedge_trade
            if hedge_used is None and client_trade.form == "deposit":   # 예금 BTB: 같은 쿠폰의 콜러블 스왑 (딜러 콜 보유)
                hedge_used = cl.deposit_hedge(client_trade)
            deal = build_deal(client_trade, client, dealer, hedge=hedge_used, fee_location=loc_key,
                              fee=fee_in, upfront_krw=upfront * OKU, mutual_break=mutual_break)
            with st.spinner("시뮬레이션 중"):
                base = run(deal, m, params)
                be = breakeven(deal, m, params, base=base)
                # BTB에서 upfront만으로 받을 때의 손익분기: running 라인피 없는 같은 구조의 비용
                zero = None
                if hedge_kind == "btb" and loc_key != "upfront":
                    zero = run(build_deal(client_trade, client, dealer, fee_location="upfront", mutual_break=mutual_break),
                               m, params)
                # upfront 방식에서 running으로 대신 받는다면: upfront 0, 고객 다리 라인피 0에서 손익분기
                be_running = None
                if loc_key == "upfront":
                    be_running = breakeven(build_deal(client_trade, client, dealer, hedge=hedge_used,
                                                      fee_location="client", fee=0.0, mutual_break=mutual_break), m, params)
            # 여신환산율 참고 표시 (L-088): 로컬 표가 있을 때만
            _tbl = ccf.load_table()
            ccf_use = (ccf.usage(_tbl, client_trade.product, client_trade.maturity,
                                 ccf.notional_krw(client_trade, m.spot), base.v0_client) if _tbl else None)
            # 사후 검증용 기록 (L-092). 실패해도 계산은 막지 않는다
            store.log_calculation(store.calc_record(
                deal, base, be, params, dict(market_src=st.session_state["market_src"], as_of=m.as_of,
                                             hedge_kind=hedge_kind, fee_location=loc_key,
                                             fee=fee_delta(client_trade, fee_in), upfront_krw=upfront * OKU,
                                             mutual_break=dataclasses.asdict(mutual_break) if mutual_break else None)))
            st.session_state["result"] = dict(deal=deal, base=base, be=be, zero=zero, be_running=be_running,
                                              hedge_kind=hedge_kind, loc=loc_key, fee=fee_delta(client_trade, fee_in),
                                              upfront=upfront * OKU, unit_pv=fee_unit_pv(deal, m, params), is_fx=is_fx,
                                              qu=QU, fx_units=FXU, client_no_fee=client_trade, params=params, sig=sig,
                                              product_key=product, ccf=ccf_use, bank=bank_el(deal, m, base))


def bank_el_section(res, r, be, deal, conv, fmt, UL):
    """은행 관리회계 방식 E/L 비교 (DECISIONS M30). 라인피 계산과 별개의 참고 표시."""
    bk = res["bank"]
    line_fee = res["hedge_kind"] in ("btb", "line", "ccp") and res["loc"] != "upfront"
    with st.container():
        st.caption("은행 관리회계 기준: CEM, 매월 일할, 은행간 30%, 자본비용 없음. 라인피 계산과 별개의 참고 표시")
        bank_net = r.day1 - bk.total
        k = st.columns(3)
        k[0].metric("은행식 E/L 합계 (할인 전)", f"{bk.total / OKU:,.2f}억", f"{conv(bk.total):+.2f} {UL}", delta_color="off",
                    help=f"현재가치로는 {bk.pv / OKU:,.2f}억 ({conv(bk.pv):+.2f} {UL})")
        k[1].metric("은행식 관리회계 손익", f"{bank_net / OKU:,.2f}억", f"자본비용 반영 손익 {r.net / OKU:,.2f}억과 비교",
                    delta_color="off", help="첫날 이익 - 은행식 E/L 합계 (할인 전). FTP 조달비용은 넣지 않았다")
        if line_fee:
            need_bank = res["fee"] + (bk.total - r.day1) / res["unit_pv"]
            need_ours = res["fee"] + be.extra
            k[2].metric("은행식 손익분기 라인피", fmt(need_bank), f"우리 방식 {fmt(need_ours)} (차이 {fmt(need_ours - need_bank)})",
                        delta_color="off", help="은행식 관리회계 손익 = 0이 되는 라인피. 라인피가 익스포저를 바꾸는 효과는 뺀 선형 근사")
        rows = []
        for p in bk.parties:
            rows.append({"상대방": f"{p.name} ({deal.client.name if p.name == '고객' else deal.dealer.name})",
                         "은행간": "예" if p.interbank else "아니오", "PD (하한 0.03%)": f"{p.pd:.2%}", "LGD": f"{p.lgd:.0%}",
                         "부과 비율": f"{p.weight:.0%}", "거래일 EAD 억": (p.rc[0] + p.addon[0]) / OKU,
                         "은행식 합계 억 (할인 전)": p.total / OKU, "은행식 현재가치 억": p.pv / OKU,
                         "우리 E/L 억": r.costs.get(f"E/L ({p.name})", 0.0) / OKU})
        st.dataframe(pd.DataFrame(rows).style.format({c: "{:,.2f}" for c in rows[0] if c.endswith("억") or "억 " in c}),
                     hide_index=True, width="stretch")
        st.markdown(f"우리 방식에서 은행식에 없는 비용: KVA **{r.kva / OKU:,.2f}억** ({conv(r.kva):+.2f} {UL}), "
                    f"FVA {r.funding / OKU:,.2f}억 ({conv(r.funding):+.2f} {UL}). "
                    f"E/L은 우리 {r.el / OKU:,.2f}억 vs 은행식 현재가치 {bk.pv / OKU:,.2f}억")
        ann = pd.DataFrame(bk.annual())
        for c in ann.columns:
            if c != "연도":
                ann[c] = ann[c] / OKU
        ann["합계"] = ann.drop(columns="연도").sum(axis=1)
        st.markdown("**연도별 은행식 E/L 부과액** (억원, 할인 전)")
        st.dataframe(ann.style.format({c: "{:,.3f}" for c in ann.columns if c != "연도"}), hide_index=True, width="stretch")
        st.caption("CEM EAD = 기대 재조달비용 E[max(시가, 0)] + 명목(원화) x 가산율(잔존만기 1년 이하·5년 이하·5년 초과: "
                   "금리 0%·0.5%·1.5%, 외환 1%·5%·7.5%). 매월 PD x LGD x EAD x 일수/365를 떼고 더한다 (기대값, 할인 없음). "
                   "VM 담보 상대방은 재조달비용 0, 가산율만. 은행간은 업종이 금융기관인 상대방과 CCP. 라인피 계산에는 쓰지 않는다.")


def _df_height(n_rows: int) -> int:
    """표 안 스크롤 없이 모든 행이 보이는 높이 (머리글 1행 + 행, 1행 약 35px)."""
    return 35 * (n_rows + 1) + 3


def render_result(res: dict):
    """오른쪽 결과 영역: 답(손익분기 라인피·손익) → 손익 단계 차트 → 세부 탭."""
    r, be, deal, fx_mode, rp, qu = res["base"], res["be"], res["deal"], res["is_fx"], res["params"], res["qu"]
    # 화면 단위: 통화스왑·IRS는 연 bp(조정 다리 명목 기준), FX 선도는 원/외화 1단위(엔은 100엔당, KRW가 없으면 가격/기준 통화)
    fxu = res.get("fx_units") or (qu, "원/100엔" if qu == 100 else "원/외화 1단위", "원", 2)
    UL = fxu[1] if fx_mode else "연 bp"
    dp = fxu[3] if fx_mode else 2
    conv = (lambda krw: krw / res["unit_pv"] * qu) if fx_mode else (lambda krw: krw / res["unit_pv"] * 1e4)
    fmt = (lambda d: f"{d * qu:,.{dp}f}{fxu[2]}") if fx_mode else (lambda d: f"{d * 1e4:,.2f}bp")
    hb = r.breakeven_hurdle()
    ct = res["client_no_fee"]
    hk = {"btb": "BTB", "line": "딜러 라인 Par", "ccp": "CCP", "direct": "직접 입력"}[res["hedge_kind"]]

    # ---- 답: 손익분기 조건 (헤지·수수료 방식마다 묻는 숫자가 다르다) ----
    gap_txt = lambda extra: f"{fmt(abs(extra))} {'부족' if extra > 0 else '여유'}"
    gap_color = "inverse" if be.extra > 0 else "normal"
    where = "고객" if deal.solve_on == "client" else "헤지"
    answer, second = None, None

    def fwd_rate(tr: Trade) -> float:   # 가격 통화 / 기준 통화
        k = price_leg(tr)
        return tr.legs[k].notional / tr.legs[1 - k].notional

    if res["hedge_kind"] in ("btb", "line", "ccp") and res["loc"] != "upfront":
        need = res["fee"] + be.extra
        answer = dict(label="손익분기 라인피", value=fmt(need),
                      delta=f"제안 {fmt(res['fee'])} → {gap_txt(be.extra)}", delta_color=gap_color)
        if fx_mode:
            base_k = fwd_rate(res["client_no_fee"])
            sgn = 1 if deal.client_trade.legs[price_leg(deal.client_trade)].direction == "receive" else -1
            if res["loc"] == "hedge":   # 라인피가 헤지 쪽 마진이면 고객 환율은 그대로고 헤지 환율이 바뀐다 (L-054)
                second = dict(label=f"손익분기 헤지 선도환율 ({UL})", value=f"{(base_k - sgn * need) * qu:,.{dp}f}",
                              delta=f"고객 환율 {base_k * qu:,.{dp}f} 그대로, 마진 전 헤지 {base_k * qu:,.{dp}f}",
                              delta_color="off")
            else:
                second = dict(label=f"손익분기 고객 선도환율 ({UL})", value=f"{(base_k + sgn * need) * qu:,.{dp}f}",
                              delta=f"마진 전 {base_k * qu:,.{dp}f}", delta_color="off")
        elif res["hedge_kind"] == "btb":
            second = dict(label="BTB upfront로만 받는다면", value=f"{-res['zero'].net / OKU:,.1f}억원",
                          delta="거래일 현금으로만", delta_color="off",
                          help="running 라인피 없이 거래일에 현금(upfront)으로만 받을 때의 손익분기 금액")
    elif res["loc"] == "upfront":
        answer = dict(label="손익분기 upfront", value=f"{(res['upfront'] - r.net) / OKU:,.1f}억원",
                      delta=f"입력 {res['upfront'] / OKU:,.1f}억원", delta_color="off")
        second = dict(label=f"running으로 받는다면 ({fee_loc_label('client', fx_mode)})", value=fmt(res["be_running"].extra),
                      delta="upfront 없이 고객 다리 라인피만으로", delta_color="off")
    else:   # 직접 입력: 조정 다리의 손익분기 조건
        tr = deal.client_trade if deal.solve_on == "client" else deal.hedge_trade
        if fx_mode:
            now = fwd_rate(tr)
            pl = tr.legs[price_leg(tr)]
            target = now + (1 if pl.direction == "receive" else -1) * be.extra
            answer = dict(label=f"{where} 손익분기 선도환율 ({UL})", value=f"{target * qu:,.{dp}f}",
                          delta=f"현재 {now * qu:,.{dp}f} → {gap_txt(be.extra)}", delta_color=gap_color)
        else:
            leg = tr.legs[tr.leg("receive" if deal.solve_on == "client" else "pay")]
            sign = 1 if deal.solve_on == "client" else -1
            scale, unit, nd = (100, "%", 4) if leg.kind == "fixed" else (1e4, "bp", 2)
            now, target = leg.rate * scale, (leg.rate + sign * be.extra) * scale
            answer = dict(label=f"{where} {leg.ccy} 다리 손익분기 {'금리' if leg.kind == 'fixed' else '스프레드'}",
                          value=f"{target:.{nd}f}{unit}", delta=f"현재 {now:.{nd}f}{unit} → {gap_txt(be.extra)}",
                          delta_color=gap_color)
        second = dict(label="부족분을 upfront로 받는다면", value=f"{max(-r.net, 0) / OKU:,.1f}억원",
                      delta="자본비용 반영 손익이 이미 양수면 0", delta_color="off")

    with st.container(border=True, key="hero"):
        _form = ("" if ct.call is None else (" 콜러블 예금" if ct.form == "deposit" else " 콜러블 스왑")
                 + (" (제로)" if any(l.kind == "zero" for l in ct.legs) else ""))
        st.markdown(f"<div class='res-head'>결과<span>{PRODUCTS[res.get('product_key', ct.product)]}{_form} {ct.maturity:g}년 · "
                    f"고객 {deal.client.name} · 헤지 {deal.dealer.name} ({hk})</span></div>", unsafe_allow_html=True)
        k = st.container(key="hero_top").columns([1.25, 1, 1])
        k[0].metric(**answer, help=(f"{fee_loc_label(res['loc'], fx_mode)}. " if res["loc"] != "upfront" else "")
                    + f"세후 요구수익률 {rp.hurdle_after_tax:.1%}에서 자본비용 반영 손익 = 0. 표준오차 ±{fmt(be.extra_se)}")
        k[1].metric("자본비용 반영 손익", f"{r.net / OKU:+,.2f}억원", f"{conv(r.net):+.2f} {UL}",
                    help=f"몬테카를로 표준오차 ±{r.net_se / OKU:,.2f}억 (±{abs(conv(r.net_se)):.2f} {UL}). "
                         "대조 난수, 조달이익 인정 시 FVA는 해석적")
        k[2].metric("손익분기 세후 요구수익률",
                    "0% 미만" if hb is None else (f"{hb:.1%}" if hb < 0.5 else "50% 이상"),
                    f"입력 {rp.hurdle_after_tax:.1%}", delta_color="off",
                    help="0% 미만: 어떤 요구수익률에서도 손실. 50% 이상: 찾는 범위 0~50% 밖, 50%까지 올려도 이익")
        # 한 줄 결론: 이 조건으로 부킹하면 자본비용까지 반영해 이익인가
        if res["hedge_kind"] in ("btb", "line", "ccp") and res["loc"] != "upfront":
            need = res["fee"] + be.extra
            verdict = (f"제안 라인피 {fmt(res['fee'])}는 손익분기 {fmt(need)} 이상이라 자본비용까지 반영해도 이익입니다"
                       if be.extra <= 0 else
                       f"제안 라인피 {fmt(res['fee'])}는 손익분기 {fmt(need)}보다 {fmt(be.extra)} 낮아 자본비용 반영 후 손실입니다")
            if need < 0:
                verdict += (". 손익분기가 음수라 라인피 없이도 이익이고, 고객 조건을 그만큼 양보해도 손익이 0 이상입니다")
            st.markdown(f"**{verdict}.**")
        else:
            st.markdown(f"**자본비용 반영 손익 {r.net / OKU:+,.2f}억원: "
                        + ("이 조건으로 이익입니다.**" if r.net >= 0 else "이 조건으로는 손실입니다.**"))
        if hb is None or hb >= 0.5:
            st.caption("손익분기 세후 요구수익률: " + ("어떤 요구수익률(0% 이상)에서도 손실입니다." if hb is None else
                       "요구수익률을 50%까지 올려도 이익입니다 (자본비용이 작거나 첫날 이익이 커서 요구수익률에 거의 영향을 받지 않음)."))
        k = st.columns([1.25, 1, 1])
        _z = lambda x: 0.0 if abs(x) < 0.005 else x   # -0.00 표시 막기
        k[0].metric("첫날 이익", f"{r.day1 / OKU:,.2f}억원",
                    f"고객 {_z(r.v0_client / OKU):,.2f} / 헤지 {_z(r.v0_hedge / OKU):,.2f}억원", delta_color="off")
        k[1].metric("회계 손익 (E/L만 차감)", f"{r.accounting_net / OKU:,.2f}억원", f"{conv(r.accounting_net):+.2f} {UL}")
        if second:
            k[2].metric(**second)
        if not be.converged:
            st.warning(f"손익분기 반복이 허용오차({'0.0001원' if fx_mode else '0.001bp'} = {be.tol_krw / OKU:,.4f}억) 안으로 "
                       "수렴하지 않았습니다. 마지막 순마진 "
                       f"{be.runs[-1][1].net / OKU:+,.3f}억. '반복 기록' 탭을 확인하세요.")
        if r.mc_check and r.mc_check[0] >= max(3, 0.1 * r.mc_check[1]):
            st.warning(f"음수 평균회귀(연 {min((r.kappa or {0: 0.0}).values()):+.2f})에서 시뮬레이션이 수렴하지 않았습니다: 경로 평균 시가가 "
                       f"오늘 커브의 선도가치와 {r.mc_check[1]}개 시점 중 {r.mc_check[0]}개에서 표준오차 3배 넘게 다릅니다. "
                       "화면의 표준오차는 이 편향을 반영하지 않아 작게 보일 수 있습니다. 이 결과는 신뢰하기 어렵습니다 "
                       "(만기가 길고 음수 평균회귀가 클수록 심함).")
        if r.call is not None and len(r.call["times"]):
            pr, tt = r.call["prob"], r.call["times"]
            st.caption(f"콜러블: 콜일 {len(tt)}개 (첫 콜 {tt[0]:.2f}년). 시뮬레이션 경로 기준 누적 콜 확률: 첫 콜일 {pr[0]:.0%}, "
                       f"{'5번째 콜일 ' + format(pr[4], '.0%') + ', ' if len(pr) > 4 else ''}마지막 콜일 {pr[-1]:.0%}. "
                       f"보정 sigma {r.call['sigma'].min() * 1e4:.0f}~{r.call['sigma'].max() * 1e4:.0f}bp, "
                       f"kappa {r.call['kappa']:+.3f}. 콜되면 남은 라인피도 받지 못한다 (라인피 bp는 콜 반영 연금 기준)")
        if r.mutual_break is not None:
            mb = r.mutual_break
            st.caption(f"Mutual Break: {mb['at']:g}년, {MB_TEXT[mb['side']]} (정산 시점 {mb['time']:.2f}년). 무조건 실행으로 보고 "
                       "정산 뒤 익스포저·조달·자본을 0으로 계산했다. 자본은 정산 전까지 원래 만기 기준 (break 불인정). "
                       "정산가에 남은 라인피 가치가 들어 있어 첫날 이익은 그대로다")

    # ---- 손익 단계 (첫날 이익에서 비용을 차례로 뺀다) ----
    wf = [("첫날 이익", r.day1, "합계"), ("(-) E/L", -r.el, "차감"),
          ("= 회계 손익 (E/L만 차감)", r.accounting_net, "합계")]
    wf += [(f"(-) {n}", -v, "차감") for n, v in r.costs.items() if n.startswith(("FVA", "MVA"))]
    wf += [("= 조달비용 반영 손익", r.funded_net, "합계")]
    wf += [(f"(-) {n}", -v, "차감") for n, v in r.costs.items() if n.startswith("KVA")]
    wf += [(f"(-) {n}", -v, "차감") for n, v in r.costs.items()   # 처리 비용, Mutual Break 해지·재헤지 비용
           if not n.startswith(("E/L", "FVA", "MVA", "KVA"))]
    wf += [("= 자본비용 반영 손익", r.net, "합계")]
    st.markdown("<div class='blk'>손익 단계 <span>현재가치, 억원</span></div>", unsafe_allow_html=True)
    st.altair_chart(waterfall_chart(wf, UL, conv), width="stretch")

    names = ["손익 내역", "자본·익스포저", "연도별 손익"] + (["은행식 E/L"] if res.get("bank") is not None else []) \
        + ["입력·계산 조건", "반복 기록"]
    tabs = dict(zip(names, st.tabs(names)))

    with tabs["손익 내역"]:
        wdf = pd.DataFrame([{"항목": n, "억원": nz(v / OKU), UL: nz(conv(v))} for n, v, _ in wf])
        bold = {i for i, (_, _, kind) in enumerate(wf) if kind == "합계"}
        st.dataframe(
            wdf.style.format({"억원": "{:+,.2f}", UL: "{:+,.2f}"})
               .apply(lambda row: ["font-weight: 700" if row.name in bold else ""] * len(row), axis=1),
            hide_index=True, width="stretch", height=_df_height(len(wdf)))
        st.caption("회계 손익: 첫날 평가이익에서 예상손실(E/L)만 차감한 내부 위험조정영업수익 기준. "
                   "FVA·MVA는 이후 기간 손익으로 실제 발생하는 조달비용(현재가치). "
                   "KVA는 자본비용으로, 성과평가에는 잡히지 않는 비용.")
        st.markdown("**비용 항목** (양수 = 비용)")
        cost_df = pd.DataFrame([{"항목": n, "억원": v / OKU, UL: conv(v)} for n, v in r.costs.items()])
        bar = alt.Chart(cost_df).mark_bar(color=SERIES[0], cornerRadiusEnd=4, height=14).encode(
            x=alt.X("억원:Q", title="억원"), y=alt.Y("항목:N", sort=None, title=None, axis=alt.Axis(labelLimit=260)),
            tooltip=["항목", alt.Tooltip("억원:Q", format=",.2f"), alt.Tooltip(f"{UL}:Q", format=",.2f")],
        ).properties(height=30 * len(cost_df))
        st.altair_chart(bar, width="stretch")
        st.markdown("**요구수익률 민감도** (세후, 자본비용 반영 손익)")
        hs = [0.05, 0.07, 0.09, 0.10, 0.12, 0.15]
        hdf = pd.DataFrame([{"세후 요구수익률": f"{h:.0%}", "KVA 억원": r.kva_at(h) / OKU,
                             "손익 억원": r.net_at(h) / OKU, f"손익 {UL}": conv(r.net_at(h))} for h in hs])
        st.dataframe(hdf.style.format({"KVA 억원": "{:,.2f}", "손익 억원": "{:,.2f}", f"손익 {UL}": "{:+,.2f}"}),
                     hide_index=True, width="stretch", height=_df_height(len(hdf)))
        if hb is not None and hb >= 0.5:
            worst, h_at = r.worst_net()
            st.caption(f"요구수익률이 높아지면 KVA의 할인(e^-ht)이 커져 KVA가 다시 줄어든다. 0~50% 구간 최저 손익은 "
                       f"{worst / OKU:,.2f}억 (세후 {h_at:.1%}).")

    with tabs["자본·익스포저"]:
        peak = r.total_capital.max()
        st.caption(f"최대 필요자본 {peak / OKU:,.1f}억 (최대 RWA {sum(r.rwa.values()).max() / OKU:,.0f}억), "
                   f"헤지 IM(은행이 낸 금액) 거래일 {r.im[0] / OKU:,.1f}억")
        st.markdown("**필요자본 경로** (기대값, CET1 목표비율 기준)")
        st.altair_chart(line_chart(profile_df(r.times, r.capital), "억원", stacked=True), width="stretch")
        st.markdown("**고객 익스포저와 담보**")
        st.altair_chart(line_chart(profile_df(r.times, {
            "고객 기대 익스포저 (EE)": r.ee_client, "고객 PFE 95%": r.pfe_client,
            "딜러에 낸 VM 기대값": r.vm_posted}), "억원"), width="stretch")

    with tabs["연도별 손익"]:
        st.caption("첫날 이익 인식 후 FVA 비용, 할인 전")
        pnl = pd.DataFrame(annual_pnl(r))
        for c in ["첫날 이익", "FVA 비용", "평균 RWA", "평균 필요자본"]:
            pnl[c] = pnl[c] / OKU
        st.dataframe(pnl.style.format({c: "{:,.2f}" for c in pnl.columns if c != "연도"}),
                     hide_index=True, width="stretch")

    if "은행식 E/L" in tabs:
        with tabs["은행식 E/L"]:
            bank_el_section(res, r, be, deal, conv, fmt, UL)

    with tabs["입력·계산 조건"]:
        leg_txt = "  \n".join(
            f"- {'은행 수취' if l.direction == 'receive' else '은행 지급'} {l.notional / UNIT[l.ccy][0]:,.2f}{UNIT[l.ccy][1]} "
            f"({leg_words(l)})" for l in ct.legs)
        if res["loc"] == "upfront":
            fee_txt = f"upfront {res['upfront'] / OKU:,.2f}억원"
        else:
            fee_num = res["fee"] * (1 if fx_mode else 1e4) * (100 if qu == 100 else 1)
            fee_txt = f"{fee_num:,.{dp}f}{UL}" if fx_mode else f"연 {fee_num:,.2f}bp"
            fee_txt += f" ({fee_loc_label(res['loc'], fx_mode)})"
            if res["upfront"]:
                fee_txt += f", upfront {res['upfront'] / OKU:,.2f}억원"
        st.markdown(
            f"**입력 요약** (이 결과를 계산한 입력)  \n"
            f"상품 {PRODUCTS[res.get('product_key', ct.product)]}, 만기 {ct.maturity:g}년  \n"
            f"{leg_txt}  \n"
            f"고객 {deal.client.name}, 헤지 {deal.dealer.name} ({hk}), 라인피 {fee_txt}"
            + (f"  \n콜러블 {'예금' if ct.form == 'deposit' else '스왑'}: 콜 금지 {ct.call.first:g}년, 연 {ct.call.freq}회 콜 "
               "(헤지 딜러 최적 콜, 같은 날 고객 거래 콜)" if ct.call else ""))
        if res["hedge_kind"] in ("line", "ccp"):
            ht = deal.hedge_trade
            terms = " / ".join(
                f"{'수취' if l.direction == 'receive' else '지급'} {l.ccy} "
                + (f"{l.notional / UNIT[l.ccy][0]:,.2f}{UNIT[l.ccy][1]}" if ht.product == "FXFWD"
                   else (f"{l.rate * 100:.4f}%" if l.kind == "fixed" else f"{FLOAT_INDEX[l.ccy]} + {l.rate * 1e4:.2f}bp"))
                for l in ht.legs)
            st.caption(f"{'CCP' if res['hedge_kind'] == 'ccp' else '딜러 라인'} Par 헤지 조건 (거래일 가치 0): {terms}")
        if res.get("ccf"):
            cu = res["ccf"]
            st.caption(f"참고: 여신환산율 기준 한도 사용액 {cu['total'] / OKU:,.1f}억원 = {cu['row']} 환산율 {cu['rate']:.2%} x 명목 "
                       f"{cu['notional'] / OKU:,.0f}억원 + 양의 시가 {cu['positive_mv'] / OKU:,.1f}억원 (여신 부서 표, 라인피 계산에는 쓰지 않음)")
        # 계산에 쓴 주요 파라미터 (L-091): 사후에 어떤 값으로 낸 결과인지 알 수 있게
        kap = ("과거 추정 " if rp.rate_mean_reversion is None else "관리자 입력 ") + (
            ", ".join(f"{c} {v:.3f}" for c, v in r.kappa.items()) if r.kappa else "없음")
        st.markdown("**계산에 쓴 파라미터**")
        st.caption(
            f"LGD {deal.client.lgd:.0%}, CET1 목표 {rp.capital_ratio:.1%}, 세후 요구수익률 {rp.hurdle_after_tax:.1%}, "
            f"세율 {rp.tax_rate:.1%}, KVA 조달 alpha {rp.kva_funding_spread * 1e4:.0f}bp, 금리 kappa({kap}), "
            f"금리 변동성 배수 x{rp.rate_vol_scale:g}, 경로 수 {rp.n_paths:,}, BA-CVA 한계계수 {rp.ba_cva_marginal_factor:g}, "
            f"FTP USD {rp.ftp_spread * 1e4:.0f}bp / KRW {rp.ftp_spread_krw * 1e4:.0f}bp, IM 조달 스프레드 {rp.im_funding_spread * 1e4:.0f}bp, "
            f"FBA {'인정' if rp.recognise_fba else '불인정'}, 운영위험 BIC {rp.op_risk_bic:.0%} x ILM {rp.op_risk_ilm:g} / {rp.op_risk_years}년, "
            f"건당 처리 비용 {rp.processing_cost_krw:,.0f}원, VM 상대 E/L 마진 기간 {rp.vm_mpor_days}영업일"
            + (f", Mutual Break 해지·재헤지 비용 연 {rp.break_cost_bp:g}bp"
               if deal.mutual_break is not None and deal.mutual_break.side != "both" else "")
            + (f", 채권 VM 담보차감률 {rp.bond_vm_haircut:.1%} (조달은 무담보와 같음)"
               if "bond" in (deal.client.csa.vm_collateral, deal.dealer.csa.vm_collateral) else ""))
        st.caption(f"몬테카를로 표준오차: 자본비용 반영 손익 ±{r.net_se / OKU:,.2f}억 (±{abs(conv(r.net_se)):.2f} {UL}), "
                   f"경로 {rp.n_paths:,}개 (대조 난수). 손익분기는 라인피가 고객 익스포저나 딜러 VM을 바꾸므로 같은 난수로 "
                   "다시 계산해 찾았다. "
                   + (f"FX 선도는 선도환율 마진({UL})." if fx_mode else "bp는 해당 다리 명목 기준.")
                   + " upfront는 익스포저를 바꾸지 않는다.")

    with tabs["반복 기록"]:
        st.dataframe(pd.DataFrame([{f"조정 ({UL})": d * (qu if fx_mode else 1e4), "순마진 (억원)": rr.net / OKU}
                                   for d, rr in be.runs]), hide_index=True, width="stretch")


res = st.session_state.get("result")
_code_changed = False
if res and (not isinstance(res["base"], Run) or "sig" not in res):
    # 서버 실행 중 엔진·화면 코드가 바뀌면 이전 형식의 결과가 남는다. 버리고 다시 계산하게 한다
    del st.session_state["result"]
    res = None
    _code_changed = True
with right:
    with st.container(key="res_pane"):
        if _code_changed:
            st.info("계산 코드가 바뀌어 이전 결과를 지웠습니다. '계산'을 다시 눌러 주세요.")
        if calc_errs:   # 계산을 눌렀는데 막힘: 할 일을 한 곳에 목록으로
            st.error("계산하지 못했습니다. 아래를 고친 뒤 '계산'을 다시 누르세요.  \n"
                     + "  \n".join(f"- {e}" for e in calc_errs))
        if res:
            stale = bool(calc_errs) or res["sig"] != input_signature()
            if stale and not calc_errs:
                st.warning("계산 후 입력이 바뀌었습니다. 아래(흐리게 표시) 결과는 이전 입력 기준입니다. '계산'을 다시 누르세요.")
            with st.container(key="res_stale" if stale else "res_live"):
                render_result(res)
        else:
            with st.container(border=True, key="empty"):
                st.markdown("<div class='res-head'>결과</div><div class='empty-msg'>왼쪽에서 거래·상대방·라인피를 넣고 "
                            "<b>계산</b>을 누르면 여기에 손익분기 라인피와 손익이 나옵니다.</div>", unsafe_allow_html=True)
                _todo = [] if calc_errs else validate()
                if _todo:
                    st.caption("남은 입력:  \n" + "  \n".join(f"- {e}" for e in _todo))
