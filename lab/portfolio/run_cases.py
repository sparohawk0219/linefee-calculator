"""케이스 풀 실행: cases/*.py의 사례를 모두(또는 고른 것만) 같은 시나리오에서 계산한다.

    python -m lab.portfolio.run_cases [--only 1 3] [--paths 10000] [--out local/lab/portfolio/cases.json]

시장: golden 고정 스냅샷(local/golden_snapshot/)이 있으면 그것, 없으면 최신 스냅샷. 블룸버그로 받지 않는다.
사례 파일: CASE = {"id", "title", "kind": "compare", "trades": [...]} 또는 {"kind": "incremental", "book": [...], "new": 이름},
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
    for f in sorted(CASE_DIR.glob("c*.py")):
        mod = importlib.import_module(f"lab.portfolio.cases.{f.stem}")
        if only and mod.CASE["id"] not in only:
            continue
        out.append((f.stem, mod.CASE, getattr(mod, "EXTRA", {})))
    return out


def oku(d):
    return {k: v / OKU for k, v in d.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--paths", type=int, default=10000)
    ap.add_argument("--out", default=str(ROOT / "local" / "lab" / "portfolio" / "cases.json"))
    a = ap.parse_args()
    cases = load_cases(a.only)
    pool = dict(common.TRADES)
    for stem, _, extra in cases:
        for n, v in extra.items():
            if n in pool and pool[n] is not v:
                raise ValueError(f"{stem}: 거래 이름 {n}이 겹친다")
            pool[n] = v
    used = []
    for _, c, _ in cases:
        names = c["trades"] if c["kind"] == "compare" else c["book"] + [c["new"]]
        used += [n for n in names if n not in used]

    p = BankParams(n_paths=a.paths)
    m = load()
    trades = {n: pool[n][1](m) for n in used}
    deals = {n: common.deal(m, tr) for n, tr in trades.items()}
    st = pf.setting(list(deals.items()), m, p)   # 모든 사례가 같은 경로를 쓴다
    out = {"as_of": m.as_of, "n_paths": p.n_paths, "client": common.CLIENT.name, "trades": {}, "cases": []}
    for n in used:
        m = load()   # 시장 객체는 QuantLib 평가일(전역)을 바꾼다. 거래마다 다시 읽는다 (golden과 같음)
        r = run(deals[n], m, p)
        unit = fee_unit_pv(deals[n], m, p) * 1e-4
        out["trades"][n] = {"desc": pool[n][0], "v0_oku": r.v0_client / OKU, "bp_unit_oku": unit / OKU,
                            "run_total_oku": r.total_cost / OKU, "run_total_bp": r.total_cost / unit,
                            "client_side_naked_oku": oku({k: v for k, v in pf.naked_costs(st, n).items() if k in pf.ITEMS})}
    for stem, c, _ in cases:
        row = {"file": stem, **c}
        if c["kind"] == "compare":
            res = pf.compare(st, c["trades"])
            row |= {"naked_sum_oku": oku(res["naked_sum"]), "netted_oku": oku(res["netted"])}
            print(f"[{c['id']}] {c['title']}: 건별 합 {res['naked_sum']['합계'] / OKU:.2f}억, 상계 집합 {res['netted']['합계'] / OKU:.2f}억")
        else:
            res = pf.incremental(st, c["book"], c["new"])
            unit = out["trades"][c["new"]]["bp_unit_oku"]
            row |= {"incremental_oku": oku(res["incremental"]), "naked_oku": oku(res["naked"]),
                    "incremental_bp": res["incremental"]["합계"] / OKU / unit, "naked_bp": res["naked"]["합계"] / OKU / unit,
                    "book_v0_oku": sum(out["trades"][b]["v0_oku"] for b in c["book"])}
            print(f"[{c['id']}] {c['title']}: 건별 {row['naked_bp']:.2f}bp, 증분 {row['incremental_bp']:.2f}bp")
        out["cases"].append(row)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("저장:", a.out)


if __name__ == "__main__":
    main()
