"""라인피 계산기 시장 데이터 (KRW·USD·JPY, 선택: BRL).

    python -m linefee.market        # 블룸버그 현재값 + 과거 5년 주간 변동성·상관 받기

커브는 linefee/curves.py에서 QuantLib으로 실제 상품 관행대로 부트스트랩한다.
    USD SOFR (USD 담보 할인 = 추정)      SOFR O/N 지표 참고, OIS 1주~30년        USOSFR{1Z,A,B,C,F,I,1,1F,n}
    JPY TONA (JPY 담보 할인 = 추정)      OIS 1주~30년                           JYSO{...}
    KRW CD (원화 IRS, KRW 담보 단일 커브) CD 91일 + IRS 6개월~30년               KWCDC Index, KWSWO{F,I,1,1F,n}
    KRW (USD 담보 할인)                   USDKRW 스왑포인트 1주~12개월 + CCS 2~30년  KRW{1W,1M,...,12M}, KRWNSQ{n}
    JPY (USD 담보 할인)                   USDJPY 스왑포인트 1주~12개월 + TONA/SOFR 베이시스 2~30년  JPY{...}, JYBSS{n}Y
    BRL (USD 담보 할인, 선택, M41)        USDBRL NDF 포인트 1주~10년                BCN{...}
환율: KRW 기준 1단위당 원화. JPYKRW는 블룸버그 JPYKRW 호가 그대로 (DECISIONS M20, 없으면 USDKRW/USDJPY 교차로 대신하고 안내).
      현물 호가는 현물 결제일(T+2) 기준이고, 엔진은 이를 평가일 기준으로 바꾼
      값(spot = 호가 x DF_KRW(결제일) / DF_통화(결제일))을 쓴다. 선도 = spot x DF_통화(t) / DF_KRW(t)
      BRLKRW = USDKRW / USDBRL (교차, M41).
변동성: USDKRW·JPYKRW ATM 내재변동성 만기 구조, USDJPY는 두 환율 간 내재 상관 계산용.
        BRLKRW는 호가가 없어 USDKRW·USDBRL 내재변동성과 과거 상관으로 만든다 (M41)
과거 추정: 금리 10년 주간 변화(정규), 환율 로그 주간 변화. 5년, 금요일 기준 (금요일이 휴일이면 그 주의 마지막 값).
        블룸버그에서 주간(금요일)으로 받고, 받은 값은 hist_weekly_snapshot.json에 쌓아 다음에는 빠진 주만 받는다
        (받기 전에 양을 세고 MAX_POINTS를 넘으면 멈춘다)
"""
import json
import os
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import QuantLib as ql

from market_data import SNAPSHOT as LEGACY_SNAPSHOT
from market_data import years_ago

from . import curves as cv
from .curves import Curve

# 스냅샷 폴더. LINEFEE_SNAPSHOT_DIR이 있으면 그 폴더(golden_check가 고정 스냅샷으로 계산할 때), 없으면 이 패키지 폴더
SNAPSHOT_DIR = Path(os.environ["LINEFEE_SNAPSHOT_DIR"]) if os.environ.get("LINEFEE_SNAPSHOT_DIR") else Path(__file__).parent
SNAPSHOT = SNAPSHOT_DIR / "market_snapshot.json"
CURRENCIES = ("KRW", "USD", "JPY")   # 필수 통화 (스냅샷 기준일 영업일 검사도 이 통화들)
OPTIONAL_CCYS = ("BRL",)             # 선택 통화: 스냅샷에 자료가 있을 때만 쓴다 (M41)
FX_TENORS_BRL = ["1W", "1M", "2M", "3M", "6M", "9M", "12M", "2Y", "3Y", "4Y", "5Y", "7Y", "10Y"]
YEARS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30]
SHORT_OIS = {"1W": "1Z", "1M": "A", "2M": "B", "3M": "C", "6M": "F", "9M": "I", "18M": "1F"}
FX_TENORS = ["1W", "1M", "2M", "3M", "6M", "9M", "12M"]
VOL_TENORS = [1, 3, 5, 7, 10]


def _ois(root: str) -> dict:
    out = {k: f"{root}{c} Curncy" for k, c in SHORT_OIS.items()}
    return out | {f"{n}Y": f"{root}{n} Curncy" for n in YEARS}


TICKERS = {
    "spot": {"USD": "USDKRW Curncy", "JPY": "JPYKRW Curncy", "USDJPY": "USDJPY Curncy"},
    "usd_ois": _ois("USOSFR"),
    "jpy_ois": _ois("JYSO"),
    "krw_irs": {"CD": "KWCDC Index", "6M": "KWSWOF Curncy", "9M": "KWSWOI Curncy", "18M": "KWSWO1F Curncy"}
               | {f"{n}Y": f"KWSWO{n} Curncy" for n in YEARS},
    "krw_ccs": {f"{n}Y": f"KRWNSQ{n} Curncy" for n in YEARS},
    "jpy_basis_bp": {"1Y": "JYBSS12M Curncy"} | {f"{n}Y": f"JYBSS{n}Y Curncy" for n in YEARS if n > 1},
    "fx_pts_USD": {k: f"KRW{k} Curncy" for k in FX_TENORS},
    "fx_pts_JPY": {k: f"JPY{k} Curncy" for k in FX_TENORS},
    "vol_USD": {n: f"USDKRWV{n}Y Curncy" for n in VOL_TENORS},
    "vol_JPY": {n: f"JPYKRWV{n}Y Curncy" for n in VOL_TENORS},
    "vol_USDJPY": {n: f"USDJPYV{n}Y Curncy" for n in VOL_TENORS},
    # BRL (선택, M41): 인도 불가라 오프쇼어 NDF가 커브. 2026-12-23 티커 확인 (local/data/bbg_probe)
    "fx_pts_BRL": {k: f"BCN{k} Curncy" for k in FX_TENORS_BRL},
    "vol_USDBRL": {n: f"USDBRLV{n}Y Curncy" for n in VOL_TENORS},
}
TICKERS["spot"]["USDBRL"] = "USDBRL Curncy"
# 스왑션 ATM 정규 변동성 (bp, 콜러블 M32). 커브 스냅샷과 따로 swaption_snapshot.json에 둔다 (기존 거래 값은 바뀌지 않음)
SWPT_SNAPSHOT = SNAPSHOT_DIR / "swaption_snapshot.json"


def _no_pinned_write():
    """고정 스냅샷 폴더로 돌린 프로세스(golden)에서는 새로 받지 않는다 (기준 스냅샷을 덮어쓰지 않게)."""
    if os.environ.get("LINEFEE_SNAPSHOT_DIR"):
        raise RuntimeError("LINEFEE_SNAPSHOT_DIR(고정 스냅샷)로 실행 중에는 블룸버그에서 새로 받지 않습니다.")
SWPT_EXPIRIES = ["1M", "3M", "6M", "1Y", "2Y", "3Y", "4Y", "5Y", "7Y", "10Y", "12Y", "15Y", "20Y", "25Y", "30Y"]
SWPT_TENORS = [1, 2, 3, 4, 5, 7, 10, 12, 15, 20, 25, 30]
_SWPT_LETTER = {10: "J", 12: "L", 15: "O", 20: "T", 25: "Y", 30: "Z"}   # 만기 10년 이상 + 기간 10년 이상 티커의 만기 코드


def swpt_ticker_usd(expiry: str, tenor: int) -> str:
    """USD SOFR 스왑션 ATM 정규 변동성 (ICAP). 예: 1Y10Y = USSNA110, 10Y10Y = USSNAJ10, 10Y5Y = USSNA105."""
    if expiry.endswith("M"):
        code = {"1M": "A", "3M": "C", "6M": "F"}[expiry]
    else:
        n = int(expiry[:-1])
        code = _SWPT_LETTER[n] if n >= 10 and tenor >= 10 else str(n)
    return f"USSNA{code}{tenor} ICPL Curncy"


# 원화: 온쇼어 CD 스왑션 변동성(KWSN)은 BVOL이라 못 받는다. KRW ND KOFR 스왑션 로그정규 변동성(KWNV, BGN)을 받아
# 읽을 때 CD 커브 선도 스왑금리를 곱해 정규 변동성으로 바꾼다 (2026-12-02 대조: 온쇼어 CD 스트래들 프리미엄 KWSP에서 역산한 값보다 1.5~2bp 낮음)
SWPT_KRW_EXP = {"1M": "0A", "3M": "0C", "6M": "0F", "1Y": "01", "2Y": "02", "3Y": "03", "4Y": "04", "5Y": "05",
                "7Y": "07", "10Y": "10", "15Y": "15", "20Y": "20"}


def swpt_ticker_krw(expiry: str, tenor: int) -> str:
    return f"KWNV{SWPT_KRW_EXP[expiry]}{tenor:02d} Curncy"


def expiry_years(label: str) -> float:
    return int(label[:-1]) / 12 if label.endswith("M") else float(label[:-1])


FX_POINT_SCALE = {"USD": 1.0, "JPY": 100.0, "BRL": 1e4}   # 블룸버그 FWD_SCALE: KRW 0자리, JPY 2자리, BRL NDF 4자리

HIST_TENOR = 10
HIST_TICKERS = {
    "r_USD": f"USOSFR{HIST_TENOR} Curncy",
    "r_KRW": f"KRWNSQ{HIST_TENOR} Curncy",
    "r_JPY_ois": f"JYSO{HIST_TENOR} Curncy",
    "r_JPY_basis_bp": f"JYBSS{HIST_TENOR}Y Curncy",
    "fx_USD": "USDKRW Curncy",
    "fx_JPY": "JPYKRW Curncy",
    "r_KRW_irs": f"KWSWO{HIST_TENOR} Curncy",   # 변동성만 (원화 IRS 거래의 KRW 요인)
    "r_BRL": f"BCNI{HIST_TENOR}Y Curncy",       # USDBRL NDF 내재수익률 (BD/252, %). 커브와 같은 시장 (M41)
    "fx_USDBRL": "USDBRL Curncy",              # fx_BRL = log USDKRW - log USDBRL
}
# 시뮬레이션 요인 이름: 금리 r_{통화}, 환율 fx_{통화} (KRW 대비). 새 통화는 뒤에 붙인다 (기존 상관 행렬 위치 유지)
FACTORS = ["r_USD", "r_KRW", "r_JPY", "fx_USD", "fx_JPY", "r_BRL", "fx_BRL"]

# 금리 평균회귀 kappa 추정용 다만기 과거 금리 (DECISIONS M26, Run C L-078). 기존 커브 티커를 재사용한다.
# 요인별로 sigma와 같은 상품: r_USD SOFR OIS, r_KRW KRW CCS(USD 담보), r_JPY TONA OIS + 베이시스, r_KRW_irs KRW IRS(CD)
KAPPA_TENORS = [2, 5, 10, 20, 30]
KAPPA_TICKERS = {
    "USD": {n: [f"USOSFR{n} Curncy"] for n in KAPPA_TENORS},
    "KRW": {n: [f"KRWNSQ{n} Curncy"] for n in KAPPA_TENORS},
    "JPY": {n: [f"JYSO{n} Curncy", f"JYBSS{n}Y Curncy"] for n in KAPPA_TENORS},   # OIS(%) + 베이시스(bp)
    "KRW_irs": {n: [f"KWSWO{n} Curncy"] for n in KAPPA_TENORS},
    "BRL": {n: [f"BCNI{n}Y Curncy"] for n in (2, 5, 10)},   # NDF 내재수익률은 10년까지
}
KAPPA_BOUNDS = (-0.10, 0.50)   # 추정 범위 (연). 음수는 M14 허용 범위


def hw_vol_ratio(tau, kappa: float) -> np.ndarray:
    """1요인 Hull-White(평행이동 요인 x)에서 만기 tau 제로금리 변동성 / 요인 변동성 = B(tau) / tau.

    B(tau) = (1 - e^{-kappa tau}) / kappa (kappa = 0이면 tau). 제로금리 = -ln P / tau 이고 ln P가 -B(tau) x로 움직이므로.
    """
    tau = np.asarray(tau, dtype=float)
    if abs(kappa) < 1e-12:
        return np.ones_like(tau)
    return (1 - np.exp(-kappa * tau)) / (kappa * tau)


def estimate_kappa(vols: dict, ref: float = 10.0) -> float:
    """만기별 금리 변화 변동성 {만기(년): 연 변동성}에서 1요인 Hull-White kappa를 추정한다.

    vol(tau) ∝ B(tau)/tau (hw_vol_ratio)이므로 기준 만기 대비 비율 vol(tau)/vol(ref)를 모형 비율에 로그 최소제곱으로 맞춘다.
    근사: 스왑 금리 변화를 같은 만기 제로금리 변화로 본다(만기 사이 커브 기울기 변화를 1요인이 흡수). KAPPA_BOUNDS 안에서 격자 + 이분.
    """
    taus = np.array(sorted(t for t in vols if t != ref), dtype=float)
    obs = np.log(np.array([vols[t] for t in taus]) / vols[ref])

    def loss(k):
        return float(np.sum((obs - np.log(hw_vol_ratio(taus, k) / hw_vol_ratio(ref, k))) ** 2))

    grid = np.linspace(*KAPPA_BOUNDS, 601)
    k0 = grid[int(np.argmin([loss(k) for k in grid]))]
    lo, hi = max(k0 - 0.001, KAPPA_BOUNDS[0]), min(k0 + 0.001, KAPPA_BOUNDS[1])
    for _ in range(60):   # 황금분할
        a, b = lo + 0.382 * (hi - lo), lo + 0.618 * (hi - lo)
        lo, hi = (lo, b) if loss(a) < loss(b) else (a, hi)
    return float((lo + hi) / 2)


def kappa_from_levels(levels: dict) -> tuple[float, dict]:
    """{만기: 주간 금리 수준(소수) 배열} -> (kappa, {만기: 연 변동성}). 변동성 = 주간 차분 표준편차 x sqrt(52)."""
    vols = {t: float(np.diff(v).std(ddof=1) * np.sqrt(52)) for t, v in levels.items()}
    return estimate_kappa(vols), vols


def snapshot_guide(path: Path) -> str:
    """스냅샷 파일이 없을 때 보이는 안내 (앱·테스트 공통)."""
    return (f"시장 스냅샷이 없다: {path.name} ({path})" + chr(10)
            + "스냅샷은 블룸버그 라이선스 데이터라 저장소에 없고 로컬에만 둔다 (docs/DECISIONS.md O1)." + chr(10)
            + "  - 최신 스냅샷 (linefee/market_snapshot.json): 블룸버그 터미널이 켜진 PC에서 python -m linefee.market 으로 받는다 "
            + "(blpapi 필요, requirements.txt 참고)." + chr(10)
            + "  - 회귀 기준 스냅샷 (루트 market_snapshot.json, 2026-11-11): 새로 받을 수 없다. 기존 작업 PC의 파일을 복사해 둔다." + chr(10)
            + "자세한 절차는 README.md.")


def require_snapshot(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(snapshot_guide(path))


# ---------------------------------------------------------------------------
# 날짜 (블룸버그와 무관)
# ---------------------------------------------------------------------------
def prev_business_day(d: date, ccys=CURRENCIES) -> date:
    """d 이전(d 포함) 가장 가까운, 통화들의 공통 영업일 (curves.calendar 기준)."""
    cal = cv.calendar(ccys)
    while not cal.isBusinessDay(ql.Date(d.day, d.month, d.year)):
        d -= timedelta(days=1)
    return d


def check_business_day(as_of: str, ccys=CURRENCIES) -> None:
    """as_of가 공통 영업일이 아니면 원인을 알 수 있는 오류를 낸다 (그대로 두면 부트스트랩이 지표 고정값 오류로 실패)."""
    d = date.fromisoformat(as_of)
    if prev_business_day(d, ccys) != d:
        raise ValueError(f"스냅샷 as_of={as_of}({'월화수목금토일'[d.weekday()]})는 {'·'.join(ccys)} 공통 영업일이 아니다. "
                         f"호가 기준일은 영업일이어야 한다 (직전 영업일 {prev_business_day(d, ccys)}). "
                         "스냅샷의 as_of를 호가 기준일로 고치거나 다시 받는다.")


# ---------------------------------------------------------------------------
# 주간 시계열 (과거 추정)
# ---------------------------------------------------------------------------
def friday_grid(series: list) -> list:
    """모든 계열에 값이 있는 기간의 금요일 목록 (1주 간격). series: [{날짜: 값}, ...]."""
    start = max(min(s) for s in series)
    end = min(max(s) for s in series)
    first = start + timedelta(days=(4 - start.weekday()) % 7)
    out = []
    while first <= end:
        out.append(first)
        first += timedelta(days=7)
    return out


def weekly_last(s: dict, fridays: list) -> np.ndarray:
    """각 금요일까지(그 날 포함)의 마지막 값. 금요일이 휴일이면 그 주의 마지막 값, 그 주에 값이 없으면 직전 값 (L-028).

    예전에는 한 계열이라도 값이 없는 금요일을 통째로 버려 그 구간이 2주 변화가 되었는데 sqrt(52)로 연율화해
    변동성이 과대(2022~2026 스냅샷 약 +4%)였다. 모든 금요일을 남기면 모든 차분이 1주다.
    """
    days = sorted(s)
    pos = [bisect_right(days, f) - 1 for f in fridays]
    return np.array([s[days[i]] for i in pos])


# ---------------------------------------------------------------------------
# 주간 시계열 캐시 (블룸버그에서 받은 값을 쌓아 두고 빠진 주만 받는다)
# ---------------------------------------------------------------------------
HIST_CACHE = SNAPSHOT_DIR / "hist_weekly_snapshot.json"   # {티커: {"from": 요청 시작, "to": 요청 끝, "v": {날짜: 값}}}
MAX_POINTS = 10_000   # 한 번에 받을 최대 양 (티커 x 주). 넘으면 force=True 필요 (2026-12 Desktop API 차단 재발 방지)


def last_friday(d: date) -> date:
    return d - timedelta(days=(d.weekday() - 4) % 7)


def weekly_plan(cache: dict, tickers, start: date, end: date) -> dict:
    """{(시작, 끝): [티커]} 받아야 할 구간. 캐시에 요청 기록(from~to)이 있으면 그 밖의 앞·뒤 구간만."""
    todo = {}
    for t in tickers:
        c = cache.get(t)
        if not c:
            todo.setdefault((start, end), []).append(t)
            continue
        a, b = date.fromisoformat(c["from"]), date.fromisoformat(c["to"])
        if start < a:
            todo.setdefault((start, a - timedelta(days=7)), []).append(t)
        if b < end:
            todo.setdefault((b + timedelta(days=7), end), []).append(t)
    return todo


def plan_points(todo: dict) -> int:
    return sum(len(ts) * ((b - a).days // 7 + 1) for (a, b), ts in todo.items())


def weekly_series(tickers, start: date, end: date, force: bool = False, path: Path | None = None) -> dict:
    """{티커: {금요일: 값}} start~end (end는 금요일로 맞춘다). 캐시에 없는 구간만 블룸버그 주간 조회로 받는다 (구간마다 요청 1개)."""
    path = path or HIST_CACHE
    end = last_friday(end)
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = weekly_plan(cache, tickers, start, end)
    n = plan_points(todo)
    print(f"과거 주간 시계열: 티커 {len(set(tickers))}개, 받을 구간 {len(todo)}개, 약 {n:,}개 (상한 {MAX_POINTS:,})")
    if n > MAX_POINTS and not force:
        raise SystemExit(f"받을 양 {n:,}개가 상한 {MAX_POINTS:,}개를 넘는다. 구간·티커를 줄이거나 force=True")
    if todo:
        from bbg import WEEKLY, bdh_many
        for (a, b), ts in todo.items():
            got = bdh_many(ts, "PX_LAST", a.strftime("%Y%m%d"), b.strftime("%Y%m%d"), WEEKLY)
            for t in ts:
                c = cache.setdefault(t, {"from": a.isoformat(), "to": b.isoformat(), "v": {}})
                c["v"].update({_day(d).isoformat(): v for d, v in got.get(t, [])})
                c["from"], c["to"] = min(c["from"], a.isoformat()), max(c["to"], b.isoformat())
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)   # 요청마다 저장: 중간에 실패해도 받은 값은 남는다
    lo, hi = start.isoformat(), end.isoformat()
    return {t: {date.fromisoformat(d): v for d, v in cache.get(t, {}).get("v", {}).items() if lo <= d <= hi}
            for t in tickers}


# ---------------------------------------------------------------------------
# 블룸버그
# ---------------------------------------------------------------------------
def _day(d) -> date:
    """블룸버그 날짜(datetime 또는 date) -> date."""
    return d.date() if hasattr(d, "date") and callable(d.date) else d


def fetch(years: int = 5, path: Path = SNAPSHOT, force: bool = False) -> dict:
    """현재값과 과거 추정치를 받아 스냅샷으로 저장한다. 값이 없는 테너는 빠진다.

    필수 호가(OPTIONAL_GROUPS 밖)가 하나라도 없으면 ValueError로 멈추고 기존 파일을 덮어쓰지 않는다.
    과거 시계열은 weekly_series(주간, 캐시 재사용, 상한 MAX_POINTS)로 받는다.
    """
    _no_pinned_write()
    from bbg import bdp

    tickers = [t for group in TICKERS.values() for t in group.values()]
    raw = bdp(tickers, ["PX_LAST"])
    snap = {"as_of": prev_business_day(date.today()).isoformat(), "source": "Bloomberg PX_LAST", "missing": [],
            "note": "fx_pts_*: 스왑포인트를 통화 단위로 환산한 값 (KRW 그대로, JPY / 100)"}
    for key, group in TICKERS.items():
        snap[key] = {}
        for n, t in group.items():
            if "PX_LAST" in raw.get(t, {}):
                v = raw[t]["PX_LAST"]
                if key.startswith("fx_pts_"):
                    v = v / FX_POINT_SCALE[key[-3:]]
                snap[key][str(n)] = v
            else:
                snap["missing"].append(t)

    end = last_friday(date.today())
    start = years_ago(end, years)
    ktick = sorted({t for g in KAPPA_TICKERS.values() for ts in g.values() for t in ts})
    weekly = weekly_series(sorted(set(HIST_TICKERS.values()) | set(ktick)), start, end, force=force)
    series = {k: weekly[t] for k, t in HIST_TICKERS.items()}
    fridays = friday_grid(list(series.values()))   # 모든 금요일, 휴일이면 그 주 마지막 값 (L-028)

    def col(k):
        return weekly_last(series[k], fridays)

    levels = np.vstack([
        col("r_USD") / 100,
        col("r_KRW") / 100,
        (col("r_JPY_ois") + col("r_JPY_basis_bp") / 100) / 100,
        np.log(col("fx_USD")),
        np.log(col("fx_JPY")),
        col("r_BRL") / 100,
        np.log(col("fx_USD")) - np.log(col("fx_USDBRL")),
    ])
    x = np.diff(levels, axis=1)
    vol = x.std(axis=1, ddof=1) * np.sqrt(52)
    irs_vol = float(np.diff(col("r_KRW_irs") / 100).std(ddof=1) * np.sqrt(52))
    snap["hist"] = {
        "window": f"{fridays[0]:%Y-%m-%d} ~ {fridays[-1]:%Y-%m-%d}, 주간 {x.shape[1]}개",
        "tickers": HIST_TICKERS,
        "labels": FACTORS,
        "sigma": dict(zip(FACTORS, map(float, vol))) | {"r_KRW_irs": irs_vol},  # 금리: 연 정규(소수), 환율: 로그
        "corr": np.corrcoef(x).round(6).tolist(),
        # USDKRW-USDBRL 로그 수익률 상관: BRLKRW 변동성 합성용 (M41)
        "fx_cross_corr": {"BRL": float(np.corrcoef(np.diff(np.log(col("fx_USD"))),
                                                   np.diff(np.log(col("fx_USDBRL"))))[0, 1])},
    }
    # 금리 평균회귀 kappa (M26): 요인별 2·5·10·20·30년 금리의 주간 변동성 비율로 추정. 못 받은 만기가 있으면 그 요인은 건너뛴다
    kappa, kvols = {}, {}
    for f, group in KAPPA_TICKERS.items():
        raw_k = {n: [weekly[t] for t in ts] for n, ts in group.items()}
        if any(not one for v in raw_k.values() for one in v):
            continue
        kfri = friday_grid([one for v in raw_k.values() for one in v])
        if len(kfri) < 52:
            continue
        lv = {n: (weekly_last(v[0], kfri) + (weekly_last(v[1], kfri) / 100 if len(v) > 1 else 0)) / 100
              for n, v in raw_k.items()}   # JPY: OIS(%) + 베이시스(bp)/100 -> %
        kappa[f], kvols[f] = kappa_from_levels(lv)
    if kappa:
        snap["hist"]["kappa"] = kappa
        snap["hist"]["kappa_vols"] = {f: {str(n): v for n, v in d.items()} for f, d in kvols.items()}
        snap["hist"]["kappa_tickers"] = {f: {str(n): ts for n, ts in g.items()} for f, g in KAPPA_TICKERS.items()}
    check_snapshot(snap)   # 필수 호가가 빠졌으면 여기서 예외: 기존 파일은 그대로 둔다 (L-022)
    try:                   # 스왑션 변동성(콜러블 전용)은 따로 저장한다. 실패해도 커브 스냅샷은 저장한다
        fetch_swaptions()
    except Exception as e:  # noqa: BLE001
        snap["swaption_error"] = str(e)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)   # 다 쓴 뒤에 교체: 쓰다 실패해도 기존 스냅샷이 남는다
    return snap


def fetch_swaptions(path: Path = SWPT_SNAPSHOT) -> dict:
    """USD SOFR 스왑션 ATM 정규 변동성(bp) 격자를 받아 따로 저장한다. 티커 이름(NAME)이 만기·기간과 맞는 값만 쓴다.

    원화 CD 스왑션은 블룸버그에서 값이 없어(2026-12-02 확인) 로컬 파일(swaption_vol_KRW.csv)로 넣는다.
    """
    _no_pinned_write()
    from bbg import bdp

    want = {(e, n): swpt_ticker_usd(e, n) for e in SWPT_EXPIRIES for n in SWPT_TENORS}
    raw = bdp(list(want.values()), ["PX_LAST", "NAME"])
    grid, missing = {}, []
    for (e, n), t in want.items():
        r = raw.get(t, {})
        name = str(r.get("NAME", "")).replace(" ", "")
        if "PX_LAST" in r and name.endswith(f"{e}{n}Y"):
            grid[f"{e}{n}Y"] = float(r["PX_LAST"])
        else:
            missing.append(t)
    want_k = {(e, n): swpt_ticker_krw(e, n) for e in SWPT_KRW_EXP for n in SWPT_TENORS}
    raw_k = bdp(list(want_k.values()), ["PX_LAST", "NAME"])
    grid_k = {}
    for (e, n), t in want_k.items():
        r = raw_k.get(t, {})
        if "PX_LAST" in r and str(r.get("NAME", "")).replace(" ", "").startswith(f"KRWNDSWPT%VOLOIS{e}"):
            grid_k[f"{e}{n}Y"] = float(r["PX_LAST"])
    snap = {"as_of": prev_business_day(date.today()).isoformat(), "source": "Bloomberg ICAP (ICPL) PX_LAST, bp",
            "USD": grid, "missing": missing,
            "KRW_lognormal": grid_k, "KRW_source": "Bloomberg KRW ND KOFR 스왑션 %VOL (KWNV, BGN), %"}
    if len(grid) < len(want) // 2:
        raise ValueError(f"USD 스왑션 변동성을 {len(grid)}/{len(want)}개만 받아 저장하지 않습니다")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return snap


def _swpt_grid(points: dict) -> dict | None:
    """{"1Y10Y": bp, ...} -> {"exp": 년, "ten": 년, "vol": 소수 격자}. 빈 칸은 같은 만기의 기간 방향 선형 보간, 만기 행 전체가 비면 그 행을 뺀다."""
    exps = [e for e in SWPT_EXPIRIES if any(k.startswith(e) and k[len(e):-1].isdigit() for k in points)]
    tens = SWPT_TENORS
    rows, keep = [], []
    for e in exps:
        vals = np.array([points.get(f"{e}{n}Y", np.nan) for n in tens], dtype=float)
        ok = np.isfinite(vals) & (vals > 0)
        if ok.sum() < 2:
            continue
        rows.append(np.interp(tens, np.array(tens)[ok], vals[ok]) / 1e4)
        keep.append(expiry_years(e))
    if len(rows) < 2:
        return None
    return {"exp": np.array(keep), "ten": np.array(tens, dtype=float), "vol": np.vstack(rows)}


def read_swpt_csv(path: Path) -> dict:
    """로컬 스왑션 변동성 표 (bp). 첫 줄: expiry,1Y,2Y,... / 다음 줄: 1Y,값,... -> {"1Y1Y": 값, ...}."""
    import csv
    out = {}
    with open(path, encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    head = [h.strip().upper() for h in rows[0][1:]]
    for r in rows[1:]:
        if not r or not r[0].strip():
            continue
        e = r[0].strip().upper()
        for h, v in zip(head, r[1:]):
            try:
                out[f"{e}{h}"] = float(v)
            except ValueError:
                pass
    return out


def _split_swpt_key(k: str) -> tuple[str, int]:
    """"1Y10Y" -> ("1Y", 10), "6M5Y" -> ("6M", 5)."""
    import re
    mt = re.fullmatch(r"(\d+[MY])(\d+)Y", k)
    return mt.group(1), int(mt.group(2))


def _krw_fwd_swap(cd: Curve, expiry: float, tenor: float) -> float:
    """CD 커브 선도 스왑금리 (분기 지급 근사)."""
    ts = expiry + np.arange(1, int(round(tenor * 4)) + 1) / 4.0
    return float((cd.df(expiry) - cd.df(expiry + tenor)) / np.sum(0.25 * cd.df(ts)))


def _swpt_krw_csv() -> Path:
    """로컬 KRW 스왑션 변동성 CSV 경로 (데이터 폴더: LINEFEE_DATA_DIR 또는 data/)."""
    d = Path(os.environ["LINEFEE_DATA_DIR"]) if os.environ.get("LINEFEE_DATA_DIR") else Path(__file__).resolve().parent.parent / "data"
    return d / "swaption_vol_KRW.csv"


def swaption_files(path: Path = SWPT_SNAPSHOT) -> list[Path]:
    """load_swaptions가 읽는 파일 목록 (스냅샷 JSON, 로컬 KRW CSV). 화면 캐시 키가 수정 시각을 볼 때 쓴다 (L-101)."""
    return [path, _swpt_krw_csv()]


def swaption_mtimes(path: Path = SWPT_SNAPSHOT) -> tuple:
    """swaption_files의 수정 시각 (없으면 0.0)."""
    return tuple(p.stat().st_mtime if p.exists() else 0.0 for p in swaption_files(path))


def load_swaptions(path: Path = SWPT_SNAPSHOT, krw_curve: Curve | None = None, notes: list | None = None) -> dict:
    """통화 -> 스왑션 격자. USD: swaption_snapshot.json.
    KRW: 데이터 폴더(LINEFEE_DATA_DIR 또는 data/)의 swaption_vol_KRW.csv가 있으면 그것(정규, bp), 없으면 스냅샷의
    KOFR 로그정규 변동성 x CD 선도 스왑금리 (krw_curve가 있을 때).

    파일이 깨졌으면 그 출처의 격자만 없는 것으로 두고 사유를 notes에 넣는다 (L-106). 다른 통화·비콜러블 계산은 막지 않는다.
    """
    notes = notes if notes is not None else []
    out = {}

    def fail(what: str, err: Exception):
        notes.append(f"{what}을(를) 읽지 못해 그 스왑션 변동성 없이 진행합니다 (콜러블 계산 불가): {type(err).__name__}: {err}")

    snap = {}
    if path.exists():
        try:
            snap = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(snap, dict):
                raise ValueError("최상위가 객체가 아닙니다")
        except (OSError, ValueError) as e:     # JSONDecodeError는 ValueError
            snap = {}
            fail(path.name, e)
    try:
        if not isinstance(snap.get("USD", {}), dict):
            raise TypeError("표가 {만기기간: bp} 형식이 아닙니다")
        g = _swpt_grid(snap.get("USD", {}))
        if g:
            out["USD"] = g | {"source": f"{path.name} ({snap.get('as_of', '?')})"}
    except (AttributeError, TypeError, ValueError) as e:
        fail(f"{path.name}의 USD 표", e)
    if snap.get("KRW_lognormal") and krw_curve is not None:
        try:
            pts = {}
            for k, v in snap["KRW_lognormal"].items():
                e, n = _split_swpt_key(k)
                pts[k] = v / 100 * _krw_fwd_swap(krw_curve, expiry_years(e), float(n)) * 1e4
            g = _swpt_grid(pts)
            if g:
                out["KRW"] = g | {"source": f"{path.name} ({snap.get('as_of', '?')}, KOFR %VOL x CD 선도)"}
        except (AttributeError, TypeError, ValueError, KeyError) as e:
            fail(f"{path.name}의 KRW 로그정규 표", e)
    krw = _swpt_krw_csv()
    if krw.exists():
        try:
            g = _swpt_grid(read_swpt_csv(krw))
            if g:
                out["KRW"] = g | {"source": krw.name}
        except (OSError, ValueError, IndexError, UnicodeDecodeError) as e:
            fail(krw.name, e)
    return out


def swaption_vol(m: "MarketData", ccy: str, expiry: float, tenor: float) -> float:
    """ATM 정규 변동성 (소수). 만기·기간 방향 선형 보간, 격자 밖은 끝값."""
    g = m.swpt.get(ccy)
    if g is None:
        raise ValueError(f"{ccy} 스왑션 변동성이 없습니다 (콜러블 계산 불가). "
                         + ("블룸버그에서 스왑션 변동성을 받으세요 (fetch_swaptions)." if ccy == "USD"
                            else "데이터 폴더에 swaption_vol_KRW.csv를 넣으세요."))
    by_exp = np.array([np.interp(tenor, g["ten"], row) for row in g["vol"]])
    return float(np.interp(expiry, g["exp"], by_exp))


# ---------------------------------------------------------------------------
# 시장 객체
# ---------------------------------------------------------------------------
@dataclass
class MarketData:
    as_of: str
    spot: dict                 # 평가일 기준 1단위당 원화 (선도 공식의 출발점). KRW = 1
    spot_quote: dict           # 현물 호가 (결제일 T+2 기준). 화면 표시·명목 환산용
    disc: dict                 # 통화 -> Curve (USD 담보 할인)
    proj: dict                 # 통화 -> Curve (변동금리 추정). USD SOFR, JPY TONA, KRW CD 91일
    local: dict                # 통화 -> Curve (자국 통화 담보 할인: CCP 청산 IRS·OIS)
    fx_vol: dict               # 통화 -> {만기(년): ATM 내재변동성(소수)}, KRW 대비
    usdjpy_vol: dict = field(default_factory=dict)
    cross_vol: dict = field(default_factory=dict)   # 통화 -> {만기: USD/통화 ATM 내재변동성} (JPY 외 교차 상관 역산용, 예: BRL)
    hist: dict = field(default_factory=dict)   # labels, sigma, corr, window
    source: str = ""
    quotes: dict = field(default_factory=dict, repr=False)   # 부트스트랩에 쓴 호가 (검증·표시용)
    missing: list = field(default_factory=list)   # 스냅샷을 받을 때 값이 없던 티커 (화면 표시용)
    short_end: bool = True     # 1년 미만 상품(스왑포인트, 단기 OIS, CD)이 커브에 들어갔는지
    notes: list = field(default_factory=list)     # 읽을 때 대체한 값 등 화면 안내 (예: JPYKRW 호가 없음 -> 교차 환율)
    swpt: dict = field(default_factory=dict)      # 통화 -> 스왑션 ATM 정규 변동성 격자 (load_swaptions, 콜러블 전용)
    _curve_cache: dict = field(default_factory=dict, repr=False)   # disc_for가 만든 담보 통화 변환 커브

    def disc_for(self, leg) -> Curve:
        """다리 할인 커브 (담보 통화 커브, DECISIONS M24). leg.discount:
          "csa"   USD 현금 담보: USD 담보 커브 (USD 다리는 SOFR)
          "krw"   KRW 현금 담보: KRW 다리는 CD(원화 IRS) 커브, 외화 다리는 외화(USD 담보) x CD / KRW(USD 담보)
                  (원화 환산 현금흐름 전체를 CD 커브로 할인한 것과 같다. KOFR OIS 대신 스냅샷에 있는 CD 커브)
          "local" 자국 통화 담보 커브 (무담보 원화 IRS·달러 OIS의 기존 방식)
        """
        kind = getattr(leg, "discount", "csa")
        if kind == "local":
            return self.local[leg.ccy]
        if kind == "krw":
            if leg.ccy == "KRW":
                return self.local["KRW"]
            key = f"krw:{leg.ccy}"
            if key not in self._curve_cache:
                self._curve_cache[key] = cv.ProductCurve(self.disc[leg.ccy], self.local["KRW"], self.disc["KRW"],
                                                         f"{leg.ccy} (KRW 담보)")
            return self._curve_cache[key]
        return self.disc[leg.ccy]

    def fwd_fx(self, ccy: str, t) -> np.ndarray:
        """t 시점 선도환율 (1단위당 원화)."""
        if ccy == "KRW":
            return np.ones_like(np.asarray(t, dtype=float))
        return self.spot[ccy] * self.disc[ccy].df(t) / self.disc["KRW"].df(t)

    def schedule(self, trade, leg) -> cv.Sched:
        """다리의 실제 지급 일정 (curves.schedule, 평가일 기준 시점)."""
        return cv.schedule(self.as_of, trade.product, tuple(sorted(trade.currencies)),
                           int(round(trade.maturity * 12)), leg.freq, leg.day_count)

    def end_time(self, trade) -> float:
        """거래 마지막 지급 시점 (년, 평가일 기준)."""
        return float(max(self.schedule(trade, l).pay[-1] for l in trade.legs))

    def term_vol(self, ccy: str, t: float) -> float:
        """만기 t까지의 평균 내재변동성. 최장 만기 이후는 평탄."""
        v = self.fx_vol[ccy]
        k = sorted(v)
        return float(np.interp(t, k, [v[i] for i in k]))

    def implied_fx_corr(self, t: float, ccy: str = "JPY") -> float | None:
        """USDKRW·cKRW 로그 수익률 상관 (USDc 변동성으로 역산, c = JPY·BRL). 자료가 없으면 None.

        log USDc = log USDKRW - log cKRW 이므로
        rho = (s_USD^2 + s_c^2 - s_USDc^2) / (2 s_USD s_c)
        """
        cross = self.usdjpy_vol if ccy == "JPY" else self.cross_vol.get(ccy, {})
        if not cross or "USD" not in self.fx_vol or ccy not in self.fx_vol:
            return None
        k = sorted(cross)
        s_uj = float(np.interp(t, k, [cross[i] for i in k]))
        s_u, s_j = self.term_vol("USD", t), self.term_vol(ccy, t)
        return float(np.clip((s_u**2 + s_j**2 - s_uj**2) / (2 * s_u * s_j), -0.99, 0.99))


OPTIONAL_GROUPS = ("fx_pts_USD", "fx_pts_JPY",   # 1년 미만 스왑포인트: 없으면 short_end=False 로 읽는다
                   "fx_pts_BRL", "vol_USDBRL")    # BRL(선택, M41): 없으면 BRL 거래만 못 한다
OPTIONAL_KEYS = {("spot", "JPY"),   # JPYKRW 호가: 없으면 USDKRW/USDJPY 교차 환율로 대신하고 MarketData.notes로 안내 (M20)
                 ("spot", "USDBRL")}


RATE_GROUPS = ("usd_ois", "jpy_ois", "krw_irs", "krw_ccs")   # 호가 단위: % (4.37 = 4.37%)
HIST_KEYS = ("labels", "sigma", "corr")


def _num(v) -> bool:
    """유한한 실수인가 (None·문자열·bool·NaN·inf 제외)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and bool(np.isfinite(v))


def check_snapshot(snap: dict) -> None:
    """필수 키·테너(TICKERS 기준)가 모두 있고 값이 쓸 수 있는지 본다. 문제를 전부 모아 한 번에 알린다.

    값 검사: 모든 호가는 유한한 숫자, 금리(%)는 -1~25(전 테너가 0.1 미만이면 소수 단위로 본다), 베이시스(bp)는 +-300 이내,
    현물·변동성은 0보다 큼. hist는 labels·sigma·corr가 있어야 한다 (L-026).
    """
    lost = [f"{key}.{n}" for key, group in TICKERS.items() if key not in OPTIONAL_GROUPS
            for n in group if str(n) not in snap.get(key, {}) and (key, str(n)) not in OPTIONAL_KEYS]
    if lost:
        raise ValueError(f"스냅샷에 필수 호가가 없다 ({len(lost)}개): {', '.join(lost)}"
                         + (f". 받을 때 못 받은 티커: {', '.join(snap['missing'])}" if snap.get("missing") else ""))
    bad = []
    for key, group in TICKERS.items():
        vals = snap.get(key, {})
        for n in group:
            v = vals.get(str(n))
            if v is None and (key in OPTIONAL_GROUPS or (key, str(n)) in OPTIONAL_KEYS):
                continue
            if not _num(v):
                bad.append(f"{key}.{n}={v!r}: 유한한 숫자가 아님")
            elif key in RATE_GROUPS and not -1.0 <= v <= 25.0:
                bad.append(f"{key}.{n}={v}: 금리(%)는 -1~25")
            elif key == "jpy_basis_bp" and abs(v) > 300:
                bad.append(f"{key}.{n}={v}: 베이시스(bp)는 +-300 이내")
            elif (key == "spot" or key.startswith("vol_")) and v <= 0:
                bad.append(f"{key}.{n}={v}: 0보다 커야 함")
    for key in RATE_GROUPS:
        v = [x for x in snap.get(key, {}).values() if _num(x)]
        if len(v) >= 3 and max(abs(x) for x in v) < 0.1:
            bad.append(f"{key}: 모든 금리가 0.1 미만 (호가 단위는 %, 소수(0.0437)로 넣지 않았는지 확인)")
    hist = snap.get("hist")
    if not isinstance(hist, dict) or any(k not in hist for k in HIST_KEYS):
        bad.append(f"hist: {', '.join(HIST_KEYS)}가 있어야 함 (변동성·상관 자료)")
    if bad:
        raise ValueError(f"스냅샷 값에 문제가 있다 ({len(bad)}개): " + "; ".join(bad[:12]) + (" ..." if len(bad) > 12 else ""))


def _by_int(d: dict) -> dict:
    return {int(k): v for k, v in d.items()}


def _years(d: dict) -> dict:
    """{"1": x} 형식(예전 스냅샷)을 {"1Y": x}로."""
    return {(k if k[-1] in "WMY" or k == "CD" else f"{k}Y"): v for k, v in d.items()}


def _today_spot(quote: float, ccy: str, krw: Curve, fgn: Curve, as_of: str) -> float:
    """현물 결제일 기준 호가 -> 평가일 기준 환율."""
    ts = cv.spot_date_time(as_of, ["KRW", ccy])
    return float(quote * krw.df(ts) / fgn.df(ts))


def _set_today(as_of: str) -> ql.Date:
    today = cv.qdate(as_of)
    ql.Settings.instance().evaluationDate = today
    return today


def load(path: Path = SNAPSHOT) -> MarketData:
    require_snapshot(path)
    snap = json.loads(path.read_text(encoding="utf-8"))
    check_snapshot(snap)
    check_business_day(snap["as_of"])
    today = _set_today(snap["as_of"])
    usd_q = cv.sofr_curve(today, snap["usd_ois"])
    usd_h = ql.YieldTermStructureHandle(usd_q)
    tona_q = cv.tona_curve(today, snap["jpy_ois"])
    tona_h = ql.YieldTermStructureHandle(tona_q)
    usdkrw, usdjpy = snap["spot"]["USD"], snap["spot"]["USDJPY"]
    krw_q = cv.krw_csa_curve(today, snap["krw_ccs"], snap.get("fx_pts_USD", {}), usdkrw, usd_h)
    jpy_q = cv.jpy_csa_curve(today, snap["jpy_basis_bp"], snap.get("fx_pts_JPY", {}), usdjpy, usd_h, tona_h)
    cd_q = cv.krw_irs_curve(today, snap["krw_irs"])
    usd, tona = Curve.from_ql(usd_q, "USD SOFR"), Curve.from_ql(tona_q, "JPY TONA")
    krw, jpy = Curve.from_ql(krw_q, "KRW (USD 담보)"), Curve.from_ql(jpy_q, "JPY (USD 담보)")
    cd = Curve.from_ql(cd_q, "KRW CD (원화 IRS)")
    # JPYKRW는 블룸버그 호가 그대로 (M20: USDKRW/USDJPY 삼각과 어긋나도 조치하지 않는다). 호가가 없을 때만 교차 환율
    jpykrw, notes = snap["spot"].get("JPY"), []
    if not _num(jpykrw):
        jpykrw = usdkrw / usdjpy
        notes.append(f"JPYKRW 호가가 스냅샷에 없어 USDKRW/USDJPY 교차 환율({jpykrw:,.4f})로 대신합니다.")
    quote = {"KRW": 1.0, "USD": usdkrw, "JPY": jpykrw}
    spot = {"KRW": 1.0, "USD": _today_spot(usdkrw, "USD", krw, usd, snap["as_of"]),
            "JPY": _today_spot(quote["JPY"], "JPY", krw, jpy, snap["as_of"])}
    disc = {"KRW": krw, "USD": usd, "JPY": jpy}
    fx_vol = {c: {k: v / 100 for k, v in _by_int(snap[f"vol_{c}"]).items()} for c in ("USD", "JPY")}
    cross_vol = {}
    brl = _load_brl(snap, today, usd_h, fx_vol["USD"], notes)
    if brl is not None:
        curve, usdbrl, vol_ub, vol_bk = brl
        quote["BRL"] = usdkrw / usdbrl
        spot["BRL"] = _today_spot(quote["BRL"], "BRL", krw, curve, snap["as_of"])
        disc["BRL"], fx_vol["BRL"], cross_vol["BRL"] = curve, vol_bk, vol_ub
    return MarketData(
        as_of=snap["as_of"],
        spot=spot,
        spot_quote=quote,
        disc=disc,
        proj={"USD": usd, "JPY": tona, "KRW": cd},
        local={"USD": usd, "JPY": tona, "KRW": cd},
        fx_vol=fx_vol,
        usdjpy_vol={k: v / 100 for k, v in _by_int(snap["vol_USDJPY"]).items()},
        cross_vol=cross_vol,
        hist=snap.get("hist", {}),
        source=f"{path.name} ({snap['as_of']})",
        quotes={k: snap.get(k, {}) for k in ("usd_ois", "jpy_ois", "krw_irs", "krw_ccs", "jpy_basis_bp",
                                     "fx_pts_USD", "fx_pts_JPY", "fx_pts_BRL", "spot")},
        missing=list(snap.get("missing", [])),
        short_end=bool(snap.get("fx_pts_USD")),
        notes=notes,
        swpt=load_swaptions(krw_curve=cd, notes=notes),
    )


def _load_brl(snap: dict, today, usd_h, vol_uk: dict, notes: list):
    """BRL 자료(M41)가 다 있으면 (BRL 커브, USDBRL 호가, USDBRL 변동성, BRLKRW 합성 변동성), 없으면 None.

    BRLKRW 변동성: log BRLKRW = log USDKRW - log USDBRL 이므로 s^2 = s_UK^2 + s_UB^2 - 2 rho s_UK s_UB,
    rho = 과거 5년 주간 USDKRW·USDBRL 로그 수익률 상관 (hist.fx_cross_corr.BRL). 만기별 (VOL_TENORS).
    """
    usdbrl, pts, vol = snap.get("spot", {}).get("USDBRL"), snap.get("fx_pts_BRL"), snap.get("vol_USDBRL")
    hist = snap.get("hist", {})
    rho = hist.get("fx_cross_corr", {}).get("BRL")
    if not (_num(usdbrl) and pts and vol and _num(rho) and "r_BRL" in hist.get("labels", [])):
        if usdbrl or pts:
            notes.append("BRL 호가는 있으나 과거 추정(r_BRL·fx_BRL·USDKRW-USDBRL 상관)이 없어 BRL 거래는 계산하지 않습니다.")
        return None
    curve = Curve.from_ql(cv.brl_csa_curve(today, pts, usdbrl, usd_h), "BRL (USD 담보, NDF)")
    vol_ub = {k: v / 100 for k, v in _by_int(vol).items()}
    vol_bk = {k: float(np.sqrt(vol_uk[k]**2 + s**2 - 2 * rho * vol_uk[k] * s)) for k, s in vol_ub.items() if k in vol_uk}
    return curve, usdbrl, vol_ub, vol_bk


def load_legacy(path: Path = LEGACY_SNAPSHOT) -> MarketData:
    """엔/원 30년 CCS 검토에 쓴 스냅샷(market_snapshot.json, 2026-11-11)을 읽는다.

    USD 커브·USDKRW·1년 미만 상품이 없다. 그래서
      - USD 다리가 있는 거래에는 쓸 수 없다 (회귀 테스트·엔/원 검토용)
      - KRW·JPY 할인 커브는 1년물 CCS·베이시스부터 부트스트랩한다 (1년 이내는 1년 구간 선도 평탄)
      - 베이시스 헬퍼의 USD 다리(SOFR 플랫, 담보 통화)는 어떤 USD 커브에서도 Par이므로 4% 평탄 커브를 쓴다
    """
    require_snapshot(path)
    snap = json.loads(path.read_text(encoding="utf-8"))
    check_business_day(snap["as_of"], ("KRW", "JPY"))
    today = _set_today(snap["as_of"])
    usd_h = ql.YieldTermStructureHandle(cv.flat_curve(today, 0.04))
    tona_q = cv.tona_curve(today, _years(snap["jpy_ois"]))
    jpy_q = cv.jpy_csa_curve(today, _years(snap["jpy_basis_bp"]), {}, 1.0, usd_h,
                             ql.YieldTermStructureHandle(tona_q))
    krw_q = cv.krw_csa_curve(today, _years(snap["krw_ccs"]), {}, 1.0, usd_h)
    cd_q = cv.krw_irs_curve(today, _years(snap["krw_irs"]))
    krw, jpy = Curve.from_ql(krw_q, "KRW (USD 담보)"), Curve.from_ql(jpy_q, "JPY (USD 담보)")
    tona, cd = Curve.from_ql(tona_q, "JPY TONA"), Curve.from_ql(cd_q, "KRW CD (원화 IRS)")
    h = snap["hist"]
    labels = ["r_KRW", "r_JPY", "fx_JPY"]
    corr = [[1.0, h["corr_krw_jpy"], h["corr_fx_krw"]],
            [h["corr_krw_jpy"], 1.0, h["corr_fx_jpy"]],
            [h["corr_fx_krw"], h["corr_fx_jpy"], 1.0]]
    return MarketData(
        as_of=snap["as_of"],
        spot={"KRW": 1.0, "JPY": _today_spot(snap["jpykrw_spot"], "JPY", krw, jpy, snap["as_of"])},
        spot_quote={"KRW": 1.0, "JPY": snap["jpykrw_spot"]},
        disc={"KRW": krw, "JPY": jpy},
        proj={"JPY": tona, "KRW": cd},
        local={"KRW": cd, "JPY": tona},
        fx_vol={"JPY": {k: v / 100 for k, v in _by_int(snap["jpykrw_vol"]).items()}},
        hist={"labels": labels,
              "sigma": {"r_KRW": h["sigma_krw"], "r_JPY": h["sigma_jpy"], "fx_JPY": h["sigma_fx_hist"]},
              "corr": corr, "window": h["window"]},
        source=f"{path.name} ({snap['as_of']}, 엔/원 검토 기준)",
        quotes={k: _years(snap[k]) for k in ("jpy_ois", "krw_irs", "krw_ccs", "jpy_basis_bp")},
        short_end=False,
    )


if __name__ == "__main__":
    s = fetch()
    print(f"{s['as_of']} 저장: {SNAPSHOT}, 누락 {s['missing'] or '없음'}")
    print("hist", s["hist"]["window"], {k: round(v, 4) for k, v in s["hist"]["sigma"].items()})
