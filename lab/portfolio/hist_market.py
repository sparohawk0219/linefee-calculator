"""과거 체결일 시장 (실험용, lab/portfolio). 블룸버그 과거값(BDH, 읽기 전용)으로 체결일별 시장 파일을 만든다.

    python -m lab.portfolio.hist_market          # 받아 둔 series.json으로 체결일 시장 파일 다시 (블룸버그 없이, 기본)
    python -m lab.portfolio.hist_market --fetch  # 체결일마다 앞 7일만 블룸버그에서 받아 series.json에 더한 뒤 시장 파일

- 블룸버그 사용량 절약: 체결일 하나당 요청 하나(티커 전부, 체결일 - 7일 ~ 체결일)만 보낸다. 받기 전에 받을 양
  (티커 x 체결일 x 8일)을 세어 보이고, MAX_POINTS를 넘으면 --force 없이는 멈춘다. 이미 받은 체결일 구간은 다시 받지 않는다.

- 티커는 계산기 스냅샷(linefee.market.TICKERS)과 같다. 체결일 값 = 그날 이전 마지막 값(5영업일 안).
- 결과는 local/lab/portfolio/hist/ 에만 쓴다: series.json (티커별 일별 값), snap_YYYY-MM-DD.json (스냅샷 형식).
  기본 스냅샷(linefee/, local/golden_snapshot/)은 건드리지 않는다.
- 과거 추정(hist: 변동성·상관·kappa)은 체결일 par 계산에 쓰이지 않으므로 golden 스냅샷 값을 그대로 붙인다.
- SOFR 기준 원화 CCS(KRWNSQ) 호가가 있는 2022-01 이후 날짜만 쓴다.
- 변동성 테너가 빠지면 그보다 짧은 테너 중 가장 긴 값을 그대로 쓴다 (vol_filled에 기록). 체결일 par 계산에는 쓰이지 않는다.
"""
import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from linefee.market import FX_POINT_SCALE, TICKERS, load

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "local" / "lab" / "portfolio" / "hist"
GOLDEN = ROOT / "local" / "golden_snapshot" / "market_snapshot.json"
# 체결일 후보: 원/달러 1,190~1,470원, 저금리·고금리 국면을 고루. SOFR 기준 원화 CCS(KRWNSQ) 호가가 2022-01부터라
# 그 이후만 쓴다 (LIBOR 기준 KWSWNI는 KRWNSQ와의 차이가 -0.3~-1.2%p로 일정하지 않아 대용으로 쓰지 않는다)
TRADE_DATES = ["2022-02-15", "2022-06-15", "2022-10-21", "2023-06-15", "2024-03-15",
               "2024-12-27", "2025-06-16", "2026-06-15"]
GROUPS = ("spot", "usd_ois", "jpy_ois", "krw_irs", "krw_ccs", "jpy_basis_bp", "fx_pts_USD", "fx_pts_JPY",
          "vol_USD", "vol_JPY", "vol_USDJPY")
LOOKBACK_DAYS = 7      # 체결일 값 = 체결일 이전 7일 안의 마지막 값. 받는 구간도 이만큼만
MAX_POINTS = 10_000    # 한 번에 받을 수 있는 최대 양(티커 x 달력일). 넘으면 --force 필요


def tickers_all() -> list[str]:
    return sorted({t for g in GROUPS for t in TICKERS[g].values()})


def window(day: str) -> tuple[str, str]:
    return (date.fromisoformat(day) - timedelta(days=LOOKBACK_DAYS)).isoformat(), day


def covered(series: dict, day: str) -> bool:
    """이 체결일 구간을 이미 받았는지 (series["_windows"]에 기록)."""
    return list(window(day)) in series.get("_windows", [])


def fetch_series(series: dict, days: list[str], force: bool = False) -> dict:
    """체결일마다 앞 LOOKBACK_DAYS일만 받아 series에 더한다. 이미 받은 구간은 건너뛴다."""
    tickers = tickers_all()
    todo = [d for d in days if not covered(series, d)]
    est = len(tickers) * len(todo) * (LOOKBACK_DAYS + 1)
    print(f"받을 구간 {len(todo)}개 (이미 받음 {len(days) - len(todo)}개), 티커 {len(tickers)}개, "
          f"최대 {est:,}개 값 (티커 x 달력일, 영업일만 오므로 실제는 더 적음)")
    if not todo:
        return series
    if est > MAX_POINTS and not force:
        raise SystemExit(f"받을 양 {est:,} > MAX_POINTS {MAX_POINTS:,}: 체결일을 줄이거나 --force (블룸버그 사용량 주의)")
    from bbg import bdh_many
    for day in todo:
        a, b = window(day)
        got = bdh_many(tickers, "PX_LAST", a.replace("-", ""), b.replace("-", ""))
        n = 0
        for t, rows in got.items():
            s = series.setdefault(t, {})
            for d, v in rows:
                s[(d.date() if isinstance(d, datetime) else d).isoformat()] = float(v)
                n += 1
        series.setdefault("_windows", []).append([a, b])
        print(f"  {a} ~ {b}: {n}개")
    return series


def value_on(series: dict, ticker: str, day: str):
    s = series.get(ticker, {})
    d = date.fromisoformat(day)
    for k in range(LOOKBACK_DAYS + 1):
        v = s.get((d - timedelta(days=k)).isoformat())
        if v is not None:
            return v
    return None


def build_snap(series: dict, day: str, golden: dict) -> dict:
    snap = {"as_of": day, "source": "Bloomberg PX_LAST (BDH, 과거 체결일)", "missing": [],
            "note": "실험용 과거 체결일 시장 (lab/portfolio/hist_market). hist는 golden 스냅샷 값"}
    for key in GROUPS:
        snap[key] = {}
        for n, t in TICKERS[key].items():
            v = value_on(series, t, day)
            if v is None:
                snap["missing"].append(t)
                continue
            if key.startswith("fx_pts_"):
                v = v / FX_POINT_SCALE[key[-3:]]
            snap[key][str(n)] = v
    snap["vol_filled"] = []
    for key in ("vol_USD", "vol_JPY", "vol_USDJPY"):
        have = sorted(int(k) for k in snap[key])
        for n in TICKERS[key]:
            if str(n) not in snap[key] and have:
                src = max([h for h in have if h < n] or have[:1])
                snap[key][str(n)] = snap[key][str(src)]
                snap["vol_filled"].append(f"{key}.{n} <- {src}")
                snap["missing"].remove(TICKERS[key][n])
    snap["hist"] = golden["hist"]
    return snap


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true", help="블룸버그에서 체결일 앞 7일만 받기")
    ap.add_argument("--force", action="store_true", help="MAX_POINTS를 넘어도 받기")
    ap.add_argument("--offline", action="store_true", help="(기본 동작과 같음) 받아 둔 series.json만 쓰기")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    sp = OUT / "series.json"
    series = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    if a.fetch and not a.offline:
        series = fetch_series(series, TRADE_DATES, a.force)
        sp.write_text(json.dumps(series), encoding="utf-8")
    elif not series:
        raise SystemExit(f"{sp} 없음: --fetch로 먼저 받기 (블룸버그, 체결일 {len(TRADE_DATES)}개 x 앞 {LOOKBACK_DAYS}일)")
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for day in TRADE_DATES:
        snap = build_snap(series, day, golden)
        p = OUT / f"snap_{day}.json"
        p.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            m = load(p)
            msg = f"USDKRW {m.spot_quote['USD']:.1f}, JPYKRW {m.spot_quote['JPY']:.4f}, 누락 {len(snap['missing'])}"
        except Exception as e:   # 시장 파일은 남기고 이유를 보인다
            msg = f"읽기 실패: {e}"
        print(f"{day}: {msg}")


if __name__ == "__main__":
    main()
