"""데이터 디렉터리의 거래상대방 마스터와 은행 파라미터 파일 읽기·쓰기.

환경 변수 LINEFEE_DATA_DIR(없으면 저장소의 data/)에서 읽고 쓴다 (tools/prompts/B_COMMON.md 화면 계약 6).
- counterparties.csv: 거래상대방 마스터. 없으면 data/counterparties.sample.csv(가명 샘플)를 읽는다.
- bank_params.json: 관리자가 저장한 은행 파라미터. 없거나 빠진 키는 BankParams 기본값.
Streamlit에 의존하지 않는다.
"""
import csv
import hashlib
import json
import math
import os
import shutil
from datetime import datetime
from dataclasses import asdict, fields, replace
from pathlib import Path

from linefee.trade import BA_CVA_RW, CSA, BankParams, Counterparty

REPO_DATA = Path(__file__).resolve().parent.parent / "data"
SAMPLE = REPO_DATA / "counterparties.sample.csv"
MASTER_COLS = ["name", "grade", "pd_pct", "csa", "dealer_line", "credit_rw_pct", "ba_cva_sector", "vm_ccy", "rw_method", "sales_eok",
               "vm_collateral"]
VM_CCYS = ["USD", "KRW"]   # VM 담보 통화 (선택 열, 없으면 USD). FVA 조달 스프레드 선택에 쓴다
VM_COLLATERALS = ["현금", "채권"]   # VM 담보 종류 (선택 열, 빈 칸 = 현금). 채권이면 조달은 무담보와 같고 SA-CCR 담보차감률 (M37)
RW_METHODS = ["고정", "IRB"]   # 신용 RW: 고정(credit_rw_pct) 또는 기본내부등급법(PD·매출로 계산, 선택 열, 없으면 고정)
GRADES = ["투자등급", "투기등급·무등급"]
CSA_KINDS = ["없음", "VM", "VM+IM"]
LGD = 0.60   # 마스터에 없는 항목: 고정
# 관리자가 저장하는 은행 파라미터 필드 (그 밖의 필드는 BankParams 기본값 그대로)
PARAM_FIELDS = ["capital_ratio", "hurdle_after_tax", "tax_rate", "ftp_spread", "ftp_spread_krw", "kva_funding_spread",
                "kva_funding", "recognise_fba", "ba_cva_marginal_factor", "im_funding_spread", "op_risk_bic",
                "op_risk_ilm", "processing_cost_krw", "rate_vol_scale",
                "rate_mean_reversion", "n_paths", "bond_vm_haircut", "break_cost_bp", "vm_mpor_days"]


def data_dir() -> Path:
    d = os.environ.get("LINEFEE_DATA_DIR")
    return Path(d) if d else REPO_DATA


def master_path() -> Path:
    return data_dir() / "counterparties.csv"


def params_path() -> Path:
    return data_dir() / "bank_params.json"


def params_log_path() -> Path:
    """관리자 파라미터 변경 이력 (JSONL, 덧붙이기). 데이터 폴더라 gitignore다."""
    return data_dir() / "params_log.jsonl"


def calc_log_path() -> Path:
    """계산 기록 (JSONL, 덧붙이기). 데이터 폴더라 gitignore다."""
    return data_dir() / "calc_log.jsonl"



# ---------------------------------------------------------------------------
# 상대방 마스터
# ---------------------------------------------------------------------------
def parse_sales(v):
    """매출(억원) 칸 -> 실수 또는 None(빈 칸). 천 단위 쉼표는 허용한다 ('6,814.6'). 숫자가 아니면 ValueError."""
    t = str(v if v is not None else "").strip().replace(",", "")
    return float(t) if t else None


def check_row(row: dict) -> str:
    """행에 문제가 있으면 이유, 없으면 빈 문자열."""
    if not str(row.get("name", "")).strip():
        return "이름이 비어 있음"
    if row.get("grade") not in GRADES:
        return f"등급은 {' / '.join(GRADES)} 중 하나"
    if str(row.get("csa", "")).replace(" ", "") not in CSA_KINDS:
        return f"CSA는 {' / '.join(CSA_KINDS)} 중 하나"
    if row.get("ba_cva_sector") not in BA_CVA_RW:
        return "BA-CVA 업종이 목록에 없음"
    if (row.get("rw_method") or "고정") not in RW_METHODS:
        return f"RW 방식은 {' / '.join(RW_METHODS)} 중 하나"
    try:
        pd_, rw = float(row["pd_pct"]), float(row["credit_rw_pct"])
    except (KeyError, TypeError, ValueError):
        return "연 PD와 신용 위험가중치는 숫자"
    if not (math.isfinite(pd_) and math.isfinite(rw)):
        return "연 PD와 신용 위험가중치는 유한한 숫자 (nan·inf 불가)"
    if not 0.0 <= pd_ <= 100.0 or rw < 0.0:
        return "연 PD는 0~100%, 신용 위험가중치는 0 이상"
    vm = str(row.get("vm_ccy") or "").strip().upper()
    if vm and vm not in VM_CCYS:
        return f"VM 담보 통화는 {' / '.join(VM_CCYS)} 중 하나 (빈 칸이면 USD)"
    coll = vm_collateral(row)
    if coll not in VM_COLLATERALS:
        return f"VM 담보 종류는 {' / '.join(VM_COLLATERALS)} 중 하나 (빈 칸이면 현금)"
    if coll == "채권" and str(row.get("csa", "")).replace(" ", "") == "없음":
        return "채권 담보는 CSA가 VM 또는 VM+IM일 때만"
    try:
        sales = parse_sales(row.get("sales_eok"))
    except ValueError:
        return "매출(억원)은 숫자 (빈 칸 가능)"
    if sales is not None and not (math.isfinite(sales) and sales >= 0.0):
        return "매출(억원)은 0 이상의 유한한 숫자"
    return ""


def vm_collateral(row: dict) -> str:
    """VM 담보 종류 칸 (빈 칸·없는 열 = 현금). 7열·10열 옛 파일은 모두 현금이다."""
    return str(row.get("vm_collateral") or "").strip() or "현금"


def is_dealer(row: dict) -> bool:
    return str(row.get("dealer_line", "")).strip().upper() in ("Y", "YES", "TRUE", "1")


def _read(path: Path) -> tuple[dict, list]:
    """(이름 → 행, 읽지 못한 행의 안내 목록)."""
    rows, bad = {}, []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for i, r in enumerate(csv.DictReader(f), 2):
            r = {k: (v or "").strip() for k, v in r.items() if k}
            r["csa"] = r.get("csa", "").replace(" ", "")
            why = check_row(r)
            if why:
                bad.append(f"{i}행({r.get('name', '')}): {why}")
            else:
                rows[r["name"]] = r
    return rows, bad


def sample_master() -> dict:
    return _read(SAMPLE)[0]


def load_master() -> tuple[dict, list, bool]:
    """(이름 → 행, 읽지 못한 행 안내, 저장된 마스터를 읽었는지). 저장본이 없으면 샘플."""
    p = master_path()
    if p.exists():
        rows, bad = _read(p)
        return rows, bad, True
    rows, bad = _read(SAMPLE)
    return rows, bad, False


def _file_columns(path: Path) -> list:
    """파일 머리줄의 열 이름 (없거나 못 읽으면 빈 목록)."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return [c for c in (next(csv.reader(f), []) or []) if c]
    except OSError:
        return []


def unread_rows(path: Path | None = None) -> list:
    """파일에서 check_row를 통과하지 못한 행의 원문 (열 이름 -> 문자열). 마스터에 올라오지 않는 행이다."""
    p = path or master_path()
    out = []
    try:
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                r = {k: (v or "") for k, v in r.items() if k}
                if check_row({k: v.strip() for k, v in r.items()} | {"csa": r.get("csa", "").replace(" ", "")}):
                    out.append(r)
    except OSError:
        pass
    return out


def save_master(rows: dict) -> int:
    """마스터를 쓰고, 읽지 못해 rows에 없는 행(check_row 실패)의 원문 개수를 돌려준다.

    - 읽지 못한 행은 지우지 않고 원문 그대로 이어 쓴다. 같은 이름의 정상 행이 rows에 있으면(고친 것이므로) 옛 원문은 뺀다.
    - MASTER_COLS 밖의 열(비고 등)은 파일 머리줄·행에 있는 것을 그대로 이어 쓴다.
    - 열은 MASTER_COLS 11개 + 그 밖의 열. 7열·10열 옛 파일도 11열로 쓰고, VM 담보 종류 현금은 빈 칸이다 (M37).
    - 기존 파일은 쓰기 전에 counterparties.csv.bak으로 복사해 둔다 (직전 저장본 하나).
    """
    p = master_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    kept = [r for r in unread_rows(p) if r.get("name", "").strip() not in rows]
    extra = [c for c in _file_columns(p) if c not in MASTER_COLS]
    for r in [*rows.values(), *kept]:
        extra += [c for c in r if c and c not in MASTER_COLS and c not in extra]
    tmp = p.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, MASTER_COLS + extra, extrasaction="ignore", restval="")
        w.writeheader()
        for r in rows.values():   # VM 담보 종류 현금은 빈 칸으로 쓴다
            w.writerow({**r, "dealer_line": "Y" if is_dealer(r) else "N",
                        "vm_collateral": "" if vm_collateral(r) == "현금" else vm_collateral(r)})
        for r in kept:
            w.writerow(r)
    if p.exists():
        shutil.copy2(p, p.with_suffix(".csv.bak"))
    os.replace(tmp, p)
    return len(kept)


def counterparty(row: dict) -> Counterparty:
    """마스터 한 행 → Counterparty."""
    cva = BA_CVA_RW[row["ba_cva_sector"]][GRADES.index(row["grade"])]
    csa = {"없음": CSA(), "VM": CSA(vm=True), "VM+IM": CSA(vm=True, im=True)}[row["csa"].replace(" ", "")]
    ccy = str(row.get("vm_ccy") or "").strip().upper()
    if ccy in VM_CCYS:
        csa = replace(csa, ccy=ccy)
    if vm_collateral(row) == "채권":   # 차감률은 None -> 관리자 파라미터 bond_vm_haircut (M37)
        csa = replace(csa, vm_collateral="bond")
    irb = (row.get("rw_method") or "고정") == "IRB"
    sales = parse_sales(row.get("sales_eok"))   # check_row를 통과한 행이므로 숫자 또는 빈 칸
    return Counterparty(row["name"], float(row["credit_rw_pct"]) / 100, cva, float(row["pd_pct"]) / 100, LGD,
                        replace(csa), irb=irb, sales_eok=sales,
                        interbank=row["ba_cva_sector"] == "금융기관(정부보증 금융 포함)")


# ---------------------------------------------------------------------------
# 은행 파라미터
# ---------------------------------------------------------------------------
def load_params() -> BankParams:
    """저장된 값 위에 BankParams 기본값. 읽을 수 없는 파일·키는 기본값으로 둔다."""
    base = BankParams()
    try:
        saved = json.loads(params_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base
    kinds = {f.name: type(getattr(base, f.name)) for f in fields(BankParams)}
    kinds["rate_mean_reversion"] = float   # 기본값 None(과거 추정 사용) 또는 관리자 입력 실수 (M26)
    upd = {}
    for k, v in (saved.items() if isinstance(saved, dict) else []):
        if k == "rate_mean_reversion" and v is None:
            upd[k] = None
            continue
        t = kinds.get(k)
        if t is None or isinstance(v, bool) != (t is bool):
            continue
        try:
            upd[k] = t(v)
        except (TypeError, ValueError):
            pass
    return replace(base, **upd)


def _append_jsonl(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def param_changes(old: BankParams, new: BankParams) -> dict:
    """바뀐 관리자 파라미터 키 -> [이전, 이후]."""
    o, n = asdict(old), asdict(new)
    return {k: [o[k], n[k]] for k in PARAM_FIELDS if o[k] != n[k]}


def save_params(p: BankParams) -> None:
    """파라미터를 쓰고, 바뀐 키가 있으면 변경 이력(시각, 키별 전 -> 후)을 params_log.jsonl에 덧붙인다 (L-091).

    이력 기록에 실패하면 저장하지 않고 OSError를 올린다 (이력 없이 값만 바뀌지 않게).
    """
    path = params_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    changes = param_changes(load_params(), p)
    d = asdict(p)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({k: d[k] for k in PARAM_FIELDS}, ensure_ascii=False, indent=1), encoding="utf-8")
    if changes:
        _append_jsonl(params_log_path(), {"ts": datetime.now().isoformat(timespec="seconds"), "changes": changes})
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# 계산 기록 (사후 검증용, L-092)
# ---------------------------------------------------------------------------
def pseudonym(name: str) -> str:
    """상대방 이름 -> 짧은 해시 키 (기록에 실명을 남기지 않는다)."""
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


def calc_record(deal, run, be, params: BankParams, meta: dict) -> dict:
    """계산 1회의 기록 (입력 요약, 파라미터, 주요 결과). 상대방은 가명 키와 조건(등급 대신 CSA·RW·PD)만 남긴다.

    deal: 거래 묶음(client_trade, client, dealer), run: 기본 계산 결과, be: 손익분기, meta: 화면 쪽 입력(시장·라인피 등).
    """
    def cp(c):
        return {"key": pseudonym(c.name), "csa": [c.csa.vm, c.csa.im, c.csa.ccy, c.csa.vm_collateral], "credit_rw": c.credit_rw,
                "cva_rw": c.cva_rw, "pd": c.pd, "lgd": c.lgd, "irb": c.irb}

    ct = deal.client_trade
    return {
        "input": {"product": ct.product, "maturity": ct.maturity,
                  "legs": [{"ccy": l.ccy, "notional": l.notional, "direction": l.direction, "kind": l.kind,
                            "rate": l.rate, "freq": l.freq} for l in ct.legs],
                  "client": cp(deal.client), "dealer": cp(deal.dealer), **meta},
        "params": asdict(params),
        "result": {"net_krw": run.net, "net_se_krw": run.net_se, "day1_krw": run.day1, "accounting_net_krw": run.accounting_net,
                   "costs_krw": dict(run.costs), "breakeven_extra": be.extra if be is not None else None,
                   "breakeven_hurdle": run.breakeven_hurdle(), "kappa": run.kappa},
    }


def log_calculation(rec: dict) -> bool:
    """계산 기록 한 줄을 calc_log.jsonl에 덧붙인다. 실패해도 계산을 막지 않고 False를 돌려준다."""
    try:
        _append_jsonl(calc_log_path(), {"ts": datetime.now().isoformat(timespec="seconds"), **rec})
        return True
    except (OSError, TypeError, ValueError):
        return False
