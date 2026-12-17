"""값 불변 게이트: 고정 거래 세트를 고정 시드로 계산해 로컬 기준값과 비교한다.

    python tools/golden_check.py            # 기준값과 비교 (다르면 전/후 표, 종료 코드 1)
    python tools/golden_check.py --write    # 기준값 새로 쓰기 (사용자 승인 후에만)
    python tools/golden_check.py --ui       # 대시보드 경로(AppTest)도 함께 비교
    python tools/golden_check.py --only CCS_USDKRW_5Y_LINE
    python tools/golden_check.py --ui --save local/a2/after_L-002.json      # 지금 값을 따로 저장 (기준값은 그대로)
    python tools/golden_check.py --ui --baseline local/a2/after_L-002.json  # 그 파일과 비교 (항목별 증분 확인)

기준값은 local/golden_baseline.json (gitignore, 커밋 금지: docs/DECISIONS.md O2).

시장 스냅샷은 고정이다: 최신 커브·스왑션은 local/golden_snapshot/의 두 파일(2026-12-11 16:12 재수신본)을
LINEFEE_SNAPSHOT_DIR로 읽는다. 화면에서 블룸버그로 새로 받아도 golden은 바뀌지 않는다.
회귀 기준(엔/원, 루트 market_snapshot.json)은 새로 받을 수 없는 고정 파일이라 그대로 쓴다.
    python tools/golden_check.py --ui --live   # 지금 받아 둔 최신 스냅샷으로 (비교용, --write 불가)
기준 시장을 옮기려면 새 스냅샷 두 파일을 local/golden_snapshot/에 복사한 뒤 사용자 승인을 받고 --write --ui.
worktree에서 실행해도 메인 체크아웃의 local/을 쓴다. 회귀 기준 스냅샷이 worktree에 없으면 메인에서 복사한다.

층:
  engine  linefee를 직접 호출. 거래 30건(Mutual Break·은행간 8건, VM 상대 MPOR 6건 포함) x 지표(첫날 이익, 비용 항목, 순마진, 손익분기)
  ui      app.py를 AppTest로 실행해 예시 거래 5건의 '계산' 결과를 읽는다 (--ui)
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import ROOT, local_dir, main_root, utf8_stdout  # noqa: E402

sys.path.insert(0, str(ROOT))

BASELINE = "golden_baseline.json"
SNAPSHOTS = ["market_snapshot.json", "linefee/market_snapshot.json",   # legacy(엔/원 검토), latest
             "linefee/swaption_snapshot.json"]                          # 스왑션 변동성 (콜러블, M32)
PIN_DIR = "golden_snapshot"                    # local/ 아래. 최신·스왑션 스냅샷의 고정본 (linefee/ 두 파일)
PINNED = ("linefee/market_snapshot.json", "linefee/swaption_snapshot.json")
REL_TOL, ABS_TOL = 1e-9, 1e-3     # 원 단위 값. 같은 코드·시드·스냅샷이면 비트 단위로 같아야 한다
SEED, N_PATHS = 11, 5000          # BankParams 기본값과 같다. 여기서 명시해 기본값이 바뀌어도 고정


def snapshot_path(rel: str, live: bool) -> Path:
    """이 실행이 읽는 스냅샷 파일. 고정 모드면 최신·스왑션은 local/golden_snapshot/의 고정본."""
    return ROOT / rel if live or rel not in PINNED else local_dir() / PIN_DIR / Path(rel).name


def pin_snapshots(live: bool):
    """엔진이 최신·스왑션 스냅샷을 고정 폴더에서 읽게 한다 (linefee를 import하기 전에 불러야 한다).
    데이터 폴더도 빈 임시 폴더로: 로컬 KRW 스왑션 CSV 같은 데이터 폴더 파일이 엔진 층 값에 끼지 않게."""
    import os
    import tempfile
    os.environ["LINEFEE_DATA_DIR"] = tempfile.mkdtemp(prefix="linefee_golden_")
    if live:
        os.environ.pop("LINEFEE_SNAPSHOT_DIR", None)
        return
    d = local_dir() / PIN_DIR
    missing = [str(d / Path(rel).name) for rel in PINNED if not (d / Path(rel).name).exists()]
    if missing:
        sys.exit("golden 고정 스냅샷이 없습니다: " + ", ".join(missing)
                 + " (local/snapshots/의 보관본을 복사한다. 최신 스냅샷으로 비교하려면 --live)")
    os.environ["LINEFEE_SNAPSHOT_DIR"] = str(d)


def ensure_snapshots(live: bool = True):
    """worktree에는 gitignore된 스냅샷이 없다. 메인 체크아웃에서 복사한다 (고정 모드는 회귀 기준만)."""
    src_root = main_root()
    for rel in SNAPSHOTS:
        if not live and rel in PINNED:
            continue
        dst = ROOT / rel
        if not dst.exists():
            src = src_root / rel
            if not src.exists():
                sys.exit(f"시장 스냅샷이 없습니다: {src} (로컬 전용 파일. python -m linefee.market 으로 받는다)")
            shutil.copy2(src, dst)


def snapshot_hashes(live: bool) -> dict:
    return {rel: hashlib.sha256(snapshot_path(rel, live).read_bytes()).hexdigest()[:16] for rel in SNAPSHOTS}


# ---------------------------------------------------------------------------
# engine 층
# ---------------------------------------------------------------------------
def golden_deals():
    """(이름, 시장 종류, Deal 만드는 함수[, 은행 파라미터 바꿀 값]) 목록.
    app.py 예시 거래와 같은 조건 + 방향·수수료 위치 변형."""
    from linefee.pricing import market_hedge, par_client
    from linefee.trade import BA_CVA_RW, CSA, Counterparty, Leg, MutualBreak, Trade, build_deal

    def cva(sector, ig=True):
        return BA_CVA_RW[sector][0 if ig else 1]

    corp = "소재·에너지·산업재·농업·제조·광업"
    fin = "금융기관(정부보증 금융 포함)"
    pub = "지방정부·정부보증 비금융·공공기관"
    client_a = Counterparty("공공기관 A", 0.0, cva(pub), 0.0, 0.6, CSA())
    dealer_b = Counterparty("딜러 B", 0.50, cva(fin), 0.0, 0.6, CSA(vm=True, im=True))
    corp_cl = Counterparty("기업 고객", 1.00, cva(corp), 0.002, 0.6, CSA())
    corp_hy = Counterparty("기업 고객(무등급)", 1.00, cva(corp, False), 0.01, 0.6, CSA())
    dealer_im = Counterparty("헤지 딜러", 0.50, cva(fin), 0.0, 0.6, CSA(vm=True, im=True))
    dealer_vm = Counterparty("헤지 딜러", 0.50, cva(fin), 0.0, 0.6, CSA(vm=True))

    # CCP 거래익스포져의 SA-CCR MPOR. 화면(app.py)이 쓰는 값과 같아야 한다: linefee.trade.CCP_REG_MPOR_DAYS (없으면 이전 값 5)
    import linefee.trade as _t
    ccp_mpor = getattr(_t, "CCP_REG_MPOR_DAYS", 5)

    def ccp(ccy):
        return Counterparty("CCP", 0.02, 0.0, 0.0, 0.6,
                            CSA(vm=True, im=False, reg_mpor_days=ccp_mpor, ccy=ccy, ccp=True))

    def jpykrw(m):
        return Trade([Leg("KRW", 1e10 * m.spot_quote["JPY"], "receive", rate=0.0403, day_count="ACT/360"),
                      Leg("JPY", 1e10, "pay", rate=0.0407)], 30.0)

    def usdkrw_ccs(m):   # 은행 KRW 고정 수취 / USD SOFR 지급, 고객 조건은 시장가(화면처럼 % 소수 4자리 반올림)
        t = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive", rate=0.03, freq=4),
                   Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 5.0)
        return t.bumped(0, round(par_client(t, m).legs[0].rate, 6) - 0.03)

    def usdkrw_ccs_rev(m):   # 방향 반대: 은행 USD SOFR 수취 / KRW 고정 지급. 수취 다리(USD 스프레드)를 시장가로
        t = Trade([Leg("USD", 1e8, "receive", kind="float", freq=4, day_count="ACT/360"),
                   Leg("KRW", 1e8 * m.spot_quote["USD"], "pay", rate=0.03, freq=4)], 5.0)
        return t.bumped(0, round(par_client(t, m).legs[0].rate, 8))

    def fxfwd(m):
        t = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive"), Leg("USD", 1e8, "pay")], 1.0, "FXFWD")
        fwd = par_client(t, m).legs[0].notional / 1e8
        return Trade([Leg("KRW", round(fwd, 2) * 1e8, "receive"), Leg("USD", 1e8, "pay")], 1.0, "FXFWD")

    def irs(m, ccy, n, mat, freq, dc):   # 은행 고정 수취, 고정금리는 파(% 소수 4자리)
        mk = lambda r: Trade([Leg(ccy, n, "receive", "fixed", r, freq, dc, False, "local"),  # noqa: E731
                              Leg(ccy, n, "pay", "float", 0.0, freq, dc, False, "local")], mat, "IRS")
        par = next(l for l in market_hedge(mk(0.03), m).legs if l.kind == "fixed").rate
        return mk(round(par, 6))

    def line(tr, m, cl, dl, fee):
        return build_deal(tr, cl, dl, hedge=market_hedge(tr, m), fee_location="client", fee=fee)

    # Run C 보강 (2026-11-26): 기본내부등급법 고객(대기업·중소기업), 원화 IRS BTB·딜러 라인, KRW 담보 딜러(M24 할인)
    corp_irb = Counterparty("기업 고객(IRB)", 0.0, cva(corp), 0.002, 0.6, CSA(), irb=True)
    corp_sme = Counterparty("기업 고객(IRB 중소)", 0.0, cva(corp), 0.01, 0.6, CSA(), irb=True, sales_eok=500.0)
    dealer_krw = Counterparty("헤지 딜러(KRW 담보)", 0.20, cva(fin), 0.0, 0.6, CSA(vm=True, ccy="KRW"))

    def line_d(tr, m, cl, dl, fee):   # 딜러 담보 커브로 Par 헤지 (M24)
        return build_deal(tr, cl, dl, hedge=market_hedge(tr, m, dl), fee_location="client", fee=fee)

    # 콜러블 (M31~M33, 2026-12-02): 쿠폰은 콜 반영 파 금리(% 소수 4자리 반올림)
    from linefee.trade import CallSpec

    def callable_trade(m, ccy, n, mat, first, kind, form, recv_fixed=True):
        ffreq, dc = (4, "ACT/365") if ccy == "KRW" else (1, "ACT/360")
        if kind == "zero":
            ffreq = 1

        def mk(r):
            if form == "deposit":
                return Trade([Leg(ccy, n, "pay", kind, r, ffreq, dc, True, "local")], mat, "IRS",
                             call=CallSpec(first, 1, "bank"), form="deposit")
            fx = Leg(ccy, n, "receive" if recv_fixed else "pay", kind, r, ffreq, dc, False, "local")
            fl = Leg(ccy, n, "pay" if recv_fixed else "receive", "float", 0.0, 4 if ccy == "KRW" else 1, dc, False,
                     "local")
            return Trade([fx, fl], mat, "IRS", call=CallSpec(first, 1, "bank"))
        par = next(l for l in market_hedge(mk(0.03), m).legs if l.kind in ("fixed", "zero")).rate
        return mk(round(par, 6))

    # Mutual Break (M38, 2026-12-17)·은행간 BTB (M39): N년 1회 시가 정산. 한쪽 조항의 해지·재헤지 비용은 2bp로 경로를 고정
    def line_mb(tr, m, cl, dl, fee, at, side):
        return build_deal(tr, cl, dl, hedge=market_hedge(tr, m), fee_location="client", fee=fee,
                          mutual_break=MutualBreak(at, side))

    # VM 상대 MPOR 손실 E/L (M40, 2026-12-17): PD가 있는 VM 상대 (위의 딜러·CCP는 PD 0이라 영향 없음)
    corp_vm = Counterparty("기업 고객(VM)", 1.00, cva(corp), 0.002, 0.6, CSA(vm=True))
    corp_vmim = Counterparty("기업 고객(VM+IM)", 1.00, cva(corp), 0.002, 0.6, CSA(vm=True, im=True))
    dealer_pd = Counterparty("헤지 딜러(PD)", 0.50, cva(fin), 0.0005, 0.6, CSA(vm=True, im=True))

    return [
        ("CCS_JPYKRW_30Y_BTB_CLIENT10", "legacy",
         lambda m: build_deal(jpykrw(m), client_a, dealer_b, fee_location="client", fee=10.0)),
        ("CCS_JPYKRW_30Y_BTB_HEDGE10", "legacy",
         lambda m: build_deal(jpykrw(m), client_a, dealer_b, fee_location="hedge", fee=10.0)),
        ("CCS_JPYKRW_30Y_BTB_UPFRONT5", "legacy",
         lambda m: build_deal(jpykrw(m), client_a, dealer_b, fee_location="upfront", upfront_krw=5e8)),
        ("CCS_USDKRW_5Y_LINE", "latest", lambda m: line(usdkrw_ccs(m), m, corp_cl, dealer_im, 10.0)),
        ("CCS_USDKRW_5Y_LINE_REV_HY", "latest", lambda m: line(usdkrw_ccs_rev(m), m, corp_hy, dealer_im, 10.0)),
        ("FXFWD_USDKRW_1Y_LINE", "latest", lambda m: line(fxfwd(m), m, corp_cl, dealer_vm, 1.0)),
        ("IRS_KRW_5Y_CCP", "latest",
         lambda m: line(irs(m, "KRW", 1e11, 5.0, 4, "ACT/365"), m, corp_cl, ccp("KRW"), 5.0)),
        ("OIS_USD_3Y_CCP", "latest",
         lambda m: line(irs(m, "USD", 1e8, 3.0, 1, "ACT/360"), m, corp_cl, ccp("USD"), 5.0)),
        ("CCS_USDKRW_5Y_LINE_IRB", "latest", lambda m: line(usdkrw_ccs(m), m, corp_irb, dealer_im, 10.0)),
        ("CCS_USDKRW_5Y_LINE_IRB_SME", "latest", lambda m: line(usdkrw_ccs(m), m, corp_sme, dealer_im, 10.0)),
        ("IRS_KRW_5Y_BTB_KRWCSA", "latest",
         lambda m: build_deal(irs(m, "KRW", 1e11, 5.0, 4, "ACT/365"), corp_cl, dealer_krw, fee_location="client", fee=5.0)),
        ("IRS_KRW_5Y_LINE_KRWCSA", "latest",
         lambda m: line_d(irs(m, "KRW", 1e11, 5.0, 4, "ACT/365"), m, corp_cl, dealer_krw, 5.0)),
        ("CALL_USD_10Y_NC1_SWAP_BTB", "latest",
         lambda m: build_deal(callable_trade(m, "USD", 1e8, 10.0, 1.0, "fixed", "swap"), corp_cl, dealer_im, fee=10.0)),
        ("CALL_USD_30Y_NC1_ZERO_DEPOSIT_LINE", "latest",
         lambda m: line_d(callable_trade(m, "USD", 1e8, 30.0, 1.0, "zero", "deposit"), m, corp_cl, dealer_im, 10.0)),
        ("CALL_KRW_10Y_NC2_ZERO_SWAP_LINE", "latest",
         lambda m: line_d(callable_trade(m, "KRW", 1e11, 10.0, 2.0, "zero", "swap", recv_fixed=False), m, corp_cl,
                          dealer_krw, 10.0)),
        ("CALL_KRW_5Y_NC1_DEPOSIT_BTB", "latest",
         lambda m: build_deal(callable_trade(m, "KRW", 1e11, 5.0, 1.0, "fixed", "deposit"), corp_cl, dealer_krw,
                              fee=5.0)),
        ("MB_CCS_USDKRW_5Y_LINE_3Y_BOTH", "latest",
         lambda m: line_mb(usdkrw_ccs(m), m, corp_cl, dealer_im, 10.0, 3.0, "both")),
        ("MB_CCS_USDKRW_5Y_LINE_3Y_CLIENT_COST2", "latest",
         lambda m: line_mb(usdkrw_ccs(m), m, corp_cl, dealer_im, 10.0, 3.0, "client"), {"break_cost_bp": 2.0}),
        ("MB_CCS_USDKRW_5Y_LINE_3Y_HEDGE_COST2", "latest",
         lambda m: line_mb(usdkrw_ccs(m), m, corp_cl, dealer_im, 10.0, 3.0, "hedge"), {"break_cost_bp": 2.0}),
        ("MB_CCS_JPYKRW_30Y_BTB_10Y_BOTH", "legacy",
         lambda m: build_deal(jpykrw(m), client_a, dealer_b, fee_location="client", fee=10.0,
                              mutual_break=MutualBreak(10.0, "both"))),
        ("MB_FXFWD_USDKRW_1Y_LINE_6M_BOTH", "latest",
         lambda m: line_mb(fxfwd(m), m, corp_cl, dealer_vm, 1.0, 0.5, "both")),
        ("MB_IRS_KRW_5Y_CCP_2Y_CLIENT", "latest",
         lambda m: line_mb(irs(m, "KRW", 1e11, 5.0, 4, "ACT/365"), m, corp_cl, ccp("KRW"), 5.0, 2.0, "client")),
        ("INTERBANK_CCS_USDKRW_5Y_LINE", "latest", lambda m: line(usdkrw_ccs(m), m, dealer_b, dealer_im, 10.0)),
        ("INTERBANK_CCS_USDKRW_5Y_LINE_3Y_BOTH", "latest",
         lambda m: line_mb(usdkrw_ccs(m), m, dealer_b, dealer_im, 10.0, 3.0, "both")),
        ("MPOR_CCS_USDKRW_5Y_LINE_VMCLIENT", "latest", lambda m: line(usdkrw_ccs(m), m, corp_vm, dealer_im, 10.0)),
        ("MPOR_CCS_USDKRW_5Y_LINE_VMIMCLIENT", "latest", lambda m: line(usdkrw_ccs(m), m, corp_vmim, dealer_im, 10.0)),
        ("MPOR_CCS_USDKRW_5Y_LINE_DEALER_PD", "latest", lambda m: line(usdkrw_ccs(m), m, corp_cl, dealer_pd, 10.0)),
        ("MPOR_FXFWD_USDKRW_1Y_LINE_VMCLIENT", "latest", lambda m: line(fxfwd(m), m, corp_vm, dealer_vm, 1.0)),
        ("MPOR_CALL_USD_10Y_NC1_SWAP_BTB_VMCLIENT", "latest",
         lambda m: build_deal(callable_trade(m, "USD", 1e8, 10.0, 1.0, "fixed", "swap"), corp_vm, dealer_im, fee=10.0)),
        ("MPOR_MB_CCS_USDKRW_5Y_LINE_3Y_BOTH_VMCLIENT", "latest",
         lambda m: line_mb(usdkrw_ccs(m), m, corp_vm, dealer_im, 10.0, 3.0, "both")),
    ]


def run_metrics(r, be) -> dict:
    h = r.breakeven_hurdle()
    out = {"day1": r.day1, "v0_client": r.v0_client, "v0_hedge": r.v0_hedge, "total_cost": r.total_cost,
           "net": r.net, "accounting_net": r.accounting_net, "net_se": r.net_se,
           "breakeven_hurdle": -1.0 if h is None else float(h),
           "be.extra": be.extra, "be.extra_upfront_krw": be.extra_upfront_krw,
           "be.converged": float(be.converged), "be.n_runs": float(len(be.runs))}
    out.update({f"cost.{k}": float(v) for k, v in r.costs.items()})
    return {k: float(v) for k, v in out.items()}


def engine_layer(only=None) -> dict:
    from linefee.market import load, load_legacy
    from linefee.pricing import breakeven, run
    from linefee.trade import BankParams

    from dataclasses import replace

    p0 = BankParams(n_paths=N_PATHS, seed=SEED)
    res = {}
    for name, src, make, *over in golden_deals():
        if only and name not in only:
            continue
        p = replace(p0, **over[0]) if over else p0
        # 시장 객체는 QuantLib 평가일(전역)을 바꾼다. 거래마다 다시 읽어 실행 순서의 영향을 없앤다
        m = load_legacy() if src == "legacy" else load()
        deal = make(m)
        base = run(deal, m, p)
        res[name] = run_metrics(base, breakeven(deal, m, p, base=base))
        print(f"  engine {name}: 순마진 {res[name]['net'] / 1e8:+.3f}억", flush=True)
    return res


# ---------------------------------------------------------------------------
# ui 층
# ---------------------------------------------------------------------------
def ui_layer(only=None) -> dict:
    """app.py를 AppTest로 돌려 예시 거래의 계산 결과(session_state['result'])를 읽는다.

    거래 이름은 예시 목록의 순서로 붙인다 (UI:예시1 ...). 예시 이름을 바꿔도 같은 거래로 비교하기 위해서다.
    위젯 key 'preset'과 버튼 라벨 '계산', session_state['result']의 base·be에 의존한다.
    UI 개편으로 이 셋이 바뀌면 이 함수만 맞춰 고친다 (값 비교 기준은 그대로).
    로그인하지 않은 일반 사용자 화면으로 실행한다 (비밀값 파일이 없어도 돌아야 한다).
    """
    import os
    import tempfile

    # 화면이 읽는 데이터 디렉터리를 빈 임시 폴더로 돌린다: 로컬 상대방 마스터(data/counterparties.csv)와 관리자가 저장한
    # 은행 파라미터가 있어도 가명 샘플 마스터 + 엔진 기본값으로 계산한다 (tools/prompts/B_COMMON.md "화면 계약")
    # 시장 스냅샷은 main의 pin_snapshots가 정한 폴더(LINEFEE_SNAPSHOT_DIR)를 화면도 그대로 읽는다
    os.environ["LINEFEE_DATA_DIR"] = tempfile.mkdtemp(prefix="linefee_golden_")
    res = {}
    if (ROOT / "ui" / "testing.py").exists():
        # 화면 프레임워크를 바꾼 경우(DECISIONS O11): 화면이 내놓는 시험용 진입점으로 같은 값을 읽는다.
        # golden_results()는 일반 사용자 화면에서 예시 거래를 순서대로 불러와 '계산'한 결과 [(예시 이름, base, be)]를 돌려준다
        from ui.testing import golden_results
        for i, (name, base, be) in enumerate(golden_results(), 1):
            key = f"UI:예시{i}"
            if only and key not in only:
                continue
            res[key] = run_metrics(base, be)
            print(f"  ui     {name}: 순마진 {res[key]['net'] / 1e8:+.3f}억", flush=True)
        return res

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=600)
    at.run()
    if at.exception:
        sys.exit(f"app.py 실행 오류: {at.exception[0].value}")
    presets = list(at.selectbox(key="preset").options)
    for i, name in enumerate(presets, 1):
        key = f"UI:예시{i}"
        if only and key not in only:
            continue
        at.selectbox(key="preset").set_value(name).run()
        next(b for b in at.button if b.label == "계산").click().run()
        if at.exception:
            sys.exit(f"{name}: 계산 중 오류: {at.exception[0].value}")
        r = at.session_state["result"] if "result" in at.session_state else None
        if r is None:
            sys.exit(f"{name}: 계산 결과가 없습니다 (입력 검증 오류: {[e.value for e in at.error]})")
        res[key] = run_metrics(r["base"], r["be"])
        print(f"  ui     {name}: 순마진 {res[key]['net'] / 1e8:+.3f}억", flush=True)
    return res


# ---------------------------------------------------------------------------
# 비교
# ---------------------------------------------------------------------------
def diff_rows(old: dict, new: dict) -> list:
    rows = []
    for trade in sorted(set(old) | set(new)):
        a, b = old.get(trade), new.get(trade)
        if a is None or b is None:
            rows.append((trade, "(거래)", a is not None and "있음" or "없음", b is not None and "있음" or "없음", ""))
            continue
        for k in sorted(set(a) | set(b)):
            x, y = a.get(k), b.get(k)
            if x is None or y is None:
                rows.append((trade, k, x, y, "항목 추가·삭제"))
            elif abs(x - y) > max(ABS_TOL, REL_TOL * max(abs(x), abs(y))):
                rows.append((trade, k, x, y, f"{y - x:+,.6g}"))
    return rows


def fmt(v) -> str:
    return v if isinstance(v, str) else ("-" if v is None else f"{v:,.6f}")


def main():
    utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="기준값을 새로 쓴다 (사용자 승인 후)")
    ap.add_argument("--ui", action="store_true", help="대시보드 경로(AppTest)도 계산한다")
    ap.add_argument("--only", nargs="*", help="이 이름의 거래만")
    ap.add_argument("--baseline", default=None, help=f"기준값 파일 (기본 local/{BASELINE})")
    ap.add_argument("--save", default=None, help="지금 값을 이 파일에 저장한다 (기준값 파일은 건드리지 않는다)")
    ap.add_argument("--live", action="store_true",
                    help=f"고정 스냅샷(local/{PIN_DIR}/) 대신 지금 받아 둔 최신 스냅샷으로 계산한다 (--write 불가)")
    a = ap.parse_args()
    if a.write and a.live:
        sys.exit("--write 는 --live 와 함께 쓸 수 없습니다 (기준값은 고정 스냅샷으로만 쓴다. "
                 f"기준 시장을 옮기려면 새 스냅샷을 local/{PIN_DIR}/에 복사한다)")

    pin_snapshots(a.live)
    ensure_snapshots(a.live)
    path = Path(a.baseline) if a.baseline else local_dir() / BASELINE
    if not path.is_absolute():
        path = local_dir().parent / path        # 상대 경로는 메인 체크아웃 기준
    print(f"체크아웃 {ROOT}\n기준값   {path}\n스냅샷   "
          + ("최신 (--live)" if a.live else f"고정 {local_dir() / PIN_DIR}"))
    now = {"meta": {"seed": SEED, "n_paths": N_PATHS, "snapshots": snapshot_hashes(a.live)},
           "engine": engine_layer(a.only)}
    if a.ui:
        now["ui"] = ui_layer(a.only)

    if a.save:
        out = Path(a.save)
        if not out.is_absolute():
            out = local_dir().parent / out      # 상대 경로는 메인 체크아웃 기준 (local/ 은 메인에만 있다)
        if out.resolve() == (local_dir() / BASELINE).resolve():
            sys.exit("--save 로 기준값 파일을 덮어쓸 수 없습니다 (--write 를 쓴다)")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(now, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        print(f"지금 값 저장: {out}")

    if a.write:
        if a.only:
            sys.exit("--write 는 --only 와 함께 쓸 수 없습니다 (기준값은 전체 세트로만 쓴다)")
        if path.exists() and "ui" not in now:   # --ui 없이 다시 쓸 때 기존 ui 기준값은 남긴다
            old = json.loads(path.read_text(encoding="utf-8"))
            if "ui" in old:
                now["ui"] = old["ui"]
        path.write_text(json.dumps(now, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        print(f"기준값 저장: engine {len(now['engine'])}건" + (f", ui {len(now['ui'])}건" if "ui" in now else ""))
        return 0

    if not path.exists():
        sys.exit("기준값 파일이 없습니다. 먼저 --write --ui 로 만든다.")
    old = json.loads(path.read_text(encoding="utf-8"))
    if old["meta"] != now["meta"]:
        print("경고: 시드·경로 수·스냅샷이 기준값을 만들 때와 다릅니다. 값 차이는 코드가 아니라 이 때문일 수 있습니다.")
        print(f"  기준값 {old['meta']}\n  지금   {now['meta']}")
    rows = []
    for layer in ("engine", "ui"):
        if layer not in now:
            continue
        ref = old.get(layer, {})
        if a.only:
            ref = {k: v for k, v in ref.items() if k in now[layer]}
        rows += [(layer,) + r for r in diff_rows(ref, now[layer])]
    if not rows:
        n = sum(len(now[k]) for k in ("engine", "ui") if k in now)
        print(f"통과: {n}건 모두 기준값과 같습니다.")
        return 0
    print("\n거래별 요약 (억원. 손익분기 추가폭은 통화스왑·IRS 연 bp, FX 선도 원/외화 1단위)")
    print("| 층 | 거래 | 첫날 이익 전→후 | 비용 합계 전→후 | 순마진 전→후 | 순마진 차이 | 손익분기 추가폭 전→후 |")
    print("|---|---|---:|---:|---:|---:|---:|")
    for layer in ("engine", "ui"):
        for trade, y in sorted(now.get(layer, {}).items()):
            x = old.get(layer, {}).get(trade)
            if x is None:
                print(f"| {layer} | {trade} | (기준값에 없음) | | | | |")
                continue
            scale = 1.0 if abs(y["be.extra"]) > 0.05 else 1e4   # FX 선도는 원 단위 그대로, 나머지는 연 소수 → bp
            print(f"| {layer} | {trade} | {x['day1'] / 1e8:,.3f} → {y['day1'] / 1e8:,.3f} | "
                  f"{x['total_cost'] / 1e8:,.3f} → {y['total_cost'] / 1e8:,.3f} | "
                  f"{x['net'] / 1e8:,.3f} → {y['net'] / 1e8:,.3f} | {(y['net'] - x['net']) / 1e8:+.4f} | "
                  f"{x['be.extra'] * scale:.3f} → {y['be.extra'] * scale:.3f} |")
    print(f"\n차이 {len(rows)}개 (단위: 원. be.extra는 연 소수 또는 원/외화 1단위)")
    print("| 층 | 거래 | 항목 | 기준값 | 지금 | 차이 |\n|---|---|---|---:|---:|---:|")
    for layer, trade, k, x, y, d in rows:
        print(f"| {layer} | {trade} | {k} | {fmt(x)} | {fmt(y)} | {d} |")
    return 1


if __name__ == "__main__":
    sys.exit(main())
