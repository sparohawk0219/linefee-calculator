"""과거 체결일 시장 (실험용, lab/portfolio). 블룸버그 과거값(BDH, 읽기 전용)으로 체결일별 시장 파일을 만든다.

    python -m lab.portfolio.hist_market            # 시계열 받기(series.json) + 체결일 시장 파일
    python -m lab.portfolio.hist_market --offline  # 받아 둔 series.json으로 시장 파일만 다시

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
LOOKBACK_DAYS = 7


def fetch_series(start: str, end: str) -> dict:
    from bbg import bdh
    out = {}
    tickers = sorted({t for g in GROUPS for t in TICKERS[g].values()})
    for i, t in enumerate(tickers, 1):
        rows = bdh(t, "PX_LAST", start.replace("-", ""), end.replace("-", ""))
        out[t] = {(d.date() if isinstance(d, datetime) else d).isoformat(): float(v) for d, v in rows}
        print(f"  [{i}/{len(tickers)}] {t}: {len(out[t])}개")
    return out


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
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    sp = OUT / "series.json"
    if a.offline:
        series = json.loads(sp.read_text(encoding="utf-8"))
    else:
        start = (date.fromisoformat(TRADE_DATES[0]) - timedelta(days=14)).isoformat()
        series = fetch_series(start, TRADE_DATES[-1])
        sp.write_text(json.dumps(series), encoding="utf-8")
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
