"""케이스 풀 실행: cases/*.py의 사례를 모두(또는 고른 것만) 계산한다. 사례마다 그 사례 거래만으로 시나리오를 하나 만든다
(격자 간격은 가장 짧은 거래에 맞춤, netting.grid_dt). 같은 사례 안의 건별·상계 집합은 같은 경로다.

    python -m lab.portfolio.run_cases [--only 1 3] [--paths 10000] [--no-run] [--out local/lab/portfolio/cases.json]

시장: golden 고정 스냅샷(local/golden_snapshot/)이 있으면 그것, 없으면 최신 스냅샷. 블룸버그로 받지 않는다.
사례 파일: CASE = {"id", "title", "kind": "compare", "trades": [...]} 또는 {"kind": "incremental", "book": [...], "new": 이름},
          "client": common.CLIENTS 키 (없으면 "공사A"),
          EXTRA = {이름: (설명, m -> Trade)} (그 사례에만 쓰는 거래).
결과는 로컬(local/lab/portfolio/)에만 둔다.
"""
import argparse
import importlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PIN = ROOT / "local" / "golden_snapshot"
if PIN.exists() and "LINEFEE_SNAPSHOT_DIR" not in os.environ:
    os.environ["LINEFEE_SNAPSHOT_DIR"] = str(PIN)
sys.path.insert(0, str(ROOT))

from lab.portfolio import common  # noqa: E402
from lab.portfolio import netting as pf  # noqa: E402
from linefee.market import load  # noqa: E402
from linefee.pricing import fee_unit_pv, run  # noqa: E402
from linefee.trade import BankParams  # noqa: E402

OKU = 1e8
CASE_DIR = Path(__file__).resolve().parent / "cases"


def load_cases(only=None) -> list:
    out = []
    for f in sorted(CASE_DIR.glob("[a-z]*.py")):
        mod = importlib.import_module(f"lab.portfolio.cases.{f.stem}")
        if only and mod.CASE["id"] not in only:
            continue
        out.append((f.stem, mod.CASE, getattr(mod, "EXTRA", {})))
    return out


def bp_unit(d, m, p) -> tuple[float, str, float | None]:
    """bp 환산 단위 (원/bp), 단위 이름, FX 선도는 1원/외화 1단위의 원화 가치(원)도.
    통화스왑: 고객 다리 금리 1bp의 현재가치 (fee_unit_pv x 1e-4).
    FX 선도: fee_unit_pv는 1원/외화 1단위라 bp가 아니다. 원화 명목 x 만기 x DF(만기) x 1e-4 = 원화 명목 대비 연 1bp로 환산한다."""
    tr = d.client_trade
    if tr.product == "FXFWD":
        k = next(l for l in tr.legs if l.ccy == "KRW")
        t = m.end_time(tr)
        return k.notional * t * float(m.disc_for(k).df(t)) * 1e-4, "연 bp (원화 명목)", fee_unit_pv(d, m, p)
    return fee_unit_pv(d, m, p) * 1e-4, "bp (고객 다리 금리)", None


def oku(d):
    return {k: v / OKU for k, v in d.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--paths", type=int, default=10000)
    ap.add_argument("--out", default=str(ROOT / "local" / "lab" / "portfolio" / "cases.json"))
    ap.add_argument("--no-run", action="store_true", help="거래별 전체 원가(pricing.run) 계산 생략 (빠름)")
    ap.add_argument("--dt-div", type=float, default=pf.DT_PER_SHORTEST, help="격자: 최단 만기 / 이 값 (dt 민감도)")
    ap.add_argument("--dt-floor", type=float, default=pf.DT_FLOOR, help="격자 간격 하한 (년)")
    a = ap.parse_args()
    pf.DT_PER_SHORTEST, pf.DT_FLOOR = a.dt_div, a.dt_floor
    cases = load_cases(a.only)
    pool = dict(common.TRADES)
    for stem, _, extra in cases:
        for n, v in extra.items():
            if n in pool and pool[n] is not v:
                raise ValueError(f"{stem}: 거래 이름 {n}이 겹친다")
            pool[n] = v
    used = {}   # 고객 -> 거래 이름 목록
    for _, c, _ in cases:
        names = c["trades"] if c["kind"] == "compare" else c["book"] + [c["new"]]
        lst = used.setdefault(c.get("client", "공사A"), [])
        lst += [n for n in names if n not in lst]

    p = BankParams(n_paths=a.paths)
    out = {"n_paths": p.n_paths, "dt_div": a.dt_div, "dt_floor": a.dt_floor, "clients": {k: common.CLIENTS[k].name for k in used}, "trades": {}, "cases": []}
    deals = {}
    for cl, names in used.items():
        m = load()
        out["as_of"] = m.as_of
        deals[cl] = {n: common.deal(m, pool[n][1](m), common.CLIENTS[cl]) for n in names}
    for cl, names in used.items():
        for n in names:
            m = load()   # 시장 객체는 QuantLib 평가일(전역)을 바꾼다. 거래마다 다시 읽는다 (golden과 같음)
            d = deals[cl][n]
            unit, unit_name, won_unit = bp_unit(d, m, p)
            row = {"desc": pool[n][0], "client": cl, "bp_unit_oku": unit / OKU, "unit": unit_name,
                   **({"won_per_fx_unit_oku": won_unit / OKU} if won_unit else {})}
            if not a.no_run:
                r = run(d, m, p)
                row |= {"v0_oku": r.v0_client / OKU, "run_total_oku": r.total_cost / OKU, "run_total_bp": r.total_cost / unit}
            else:
                from linefee.engine import trade_value_today
                row["v0_oku"] = trade_value_today(d.client_trade, m) / OKU
            out["trades"][f"{cl}:{n}"] = row
    for stem, c, _ in cases:   # 사례마다 시나리오 하나 (그 사례 거래만, 격자는 가장 짧은 거래에 맞춤. netting.grid_dt)
        cl = c.get("client", "공사A")
        names = c["trades"] if c["kind"] == "compare" else c["book"] + [c["new"]]
        st = pf.setting([(n, deals[cl][n]) for n in names], load(), p)
        row = {"file": stem, "client": cl, "dt": float(st.times[1] - st.times[0]), **c}
        if c["kind"] == "compare":
            res = pf.compare(st, c["trades"])
            row |= {"naked_oku": {n: oku(v) for n, v in res["naked"].items()},
                    "naked_sum_oku": oku(res["naked_sum"]), "netted_oku": oku(res["netted"])}
            print(f"[{c['id']}] {c['title']}: 건별 합 {res['naked_sum']['합계'] / OKU:.2f}억, 상계 집합 {res['netted']['합계'] / OKU:.2f}억")
        else:
            res = pf.incremental(st, c["book"], c["new"])
            tr_row = out["trades"][f"{cl}:{c['new']}"]
            unit = tr_row["bp_unit_oku"]
            row |= {"incremental_oku": oku(res["incremental"]), "naked_oku": oku(res["naked"]), "unit": tr_row["unit"],
                    "incremental_bp": res["incremental"]["합계"] / OKU / unit, "naked_bp": res["naked"]["합계"] / OKU / unit,
                    "book_v0_oku": sum(out["trades"][f"{cl}:{b}"]["v0_oku"] for b in c["book"])}
            extra = ""
            if "won_per_fx_unit_oku" in tr_row:
                w = tr_row["won_per_fx_unit_oku"]
                row |= {"incremental_won_per_fx": res["incremental"]["합계"] / OKU / w, "naked_won_per_fx": res["naked"]["합계"] / OKU / w}
                extra = f" (원/외화: 건별 {row['naked_won_per_fx']:.4f}, 증분 {row['incremental_won_per_fx']:.4f})"
            print(f"[{c['id']}] {c['title']}: 건별 {row['naked_bp']:.2f}, 증분 {row['incremental_bp']:.2f} {tr_row['unit']}"
                  f", {res['naked']['합계'] / OKU:.3f}억 -> {res['incremental']['합계'] / OKU:.3f}억{extra}")
        out["cases"].append(row)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("저장:", a.out)


if __name__ == "__main__":
    main()
