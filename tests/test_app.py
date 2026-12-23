"""대시보드(AppTest) 확인. 스냅샷 필요. python -m tests.test_app"""
import contextlib
import os
import sys
import tempfile
from pathlib import Path

from streamlit import config as st_config
from streamlit.runtime.secrets import secrets_singleton
from streamlit.testing.v1 import AppTest

from linefee.market import SNAPSHOT, snapshot_guide
from linefee.trade import BankParams

FAILS = []


def check(label, ok):
    print(f"  {'ok  ' if ok else '실패'} {label}")
    if not ok:
        FAILS.append(label)


ADMIN_PW = "test-admin-pw"   # 시험용 값 (실제 비밀번호 아님)
DATA_DIR = tempfile.mkdtemp(prefix="linefee_test_app_")   # 시험마다 비워 쓰는 데이터 디렉터리
os.environ["LINEFEE_DATA_DIR"] = DATA_DIR


@contextlib.contextmanager
def no_secrets_file():
    """비밀값 파일(.streamlit/secrets.toml)이 없는 상태로 격리한다. 이 PC의 파일 유무에 시험이 좌우되지 않게 한다 (L-070)."""
    saved = st_config.get_option("secrets.files")
    st_config.set_option("secrets.files", [])
    secrets_singleton._reset()
    try:
        yield
    finally:
        st_config.set_option("secrets.files", saved)
        secrets_singleton._reset()


def new_app(secret=ADMIN_PW):
    for f in Path(DATA_DIR).glob("*"):   # 저장한 마스터·파라미터가 다음 시험에 새지 않게
        f.unlink()
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600)
    if secret is not None:
        at.secrets["admin_password"] = secret
    at.run()
    if at.exception:
        sys.exit(f"app.py 실행 오류: {at.exception[0].value}")
    return at


def login(at, pw=ADMIN_PW):
    at.text_input(key="admin_pw").set_value(pw).run()
    next(b for b in at.button if b.label == "관리자 로그인").click().run()
    return at


def button(at, label):
    return next(b for b in at.button if b.label == label)


def calc(at):
    button(at, "계산").click().run()
    if at.exception:
        sys.exit(f"계산 중 오류: {at.exception[0].value}")
    return at.session_state["result"]


def num(at, label):
    return next(w for w in at.number_input if w.label == label)


def test_param_ranges():
    print("은행 파라미터 범위 (L-013) - 관리자 화면")
    at = login(new_app())
    check("관리자 로그인", at.session_state["role"] == "admin")
    tax = num(at, "세율 (%)")
    check("은행 파라미터 위젯 key는 adm_로 시작", all(n.key.startswith("adm_") for n in at.number_input
                                                  if n.label in ("세율 (%)", "CET1 목표비율 (%)")))
    check("세율 min 0, max 100 미만", tax.min == 0.0 and tax.max is not None and tax.max < 100.0)
    for label in ("CET1 목표비율 (%)", "세후 요구수익률 (%)", "BA-CVA 한계계수", "금리 변동성 배수"):
        check(f"{label} min 0", num(at, label).min == 0.0)
    check("기본값 유지 (세율 27.5, CET1 13, 요구수익률 10, 한계계수 0.5, 배수 1)",
          (tax.value, num(at, "CET1 목표비율 (%)").value, num(at, "세후 요구수익률 (%)").value,
           num(at, "BA-CVA 한계계수").value, num(at, "금리 변동성 배수").value) == (27.5, 13.0, 10.0, 0.5, 1.0))
    auto = next(c for c in at.checkbox if c.key == "adm_kappa_auto")
    check("금리 평균회귀 기본은 과거 추정값 사용 (M26, L-078)", auto.value is True
          and not any(n.key == "adm_kappa" for n in at.number_input))
    auto.uncheck().run()
    check("직접 입력 kappa는 min 없음 (음수 허용, L-010)", num(at, "금리 평균회귀 (연, 모든 통화)").min is None)


def test_leg_booking():
    print("통화스왑·FX 선도 부킹 도우미: 명목 연동, 통화 관행, 방향 바꾸기, 시장가 금리")
    at = new_app()
    ss = at.session_state
    jpy = ss["cr_amt"] / ss["cp_amt"]   # 예시: 원화 다리 = 엔 다리 x 현물 호가
    at.number_input(key="cp_amt").set_value(200.0).run()
    check("엔 다리 200억엔 -> 원화 다리 현물 환산", ss["cp_ccy"] == "JPY" and abs(ss["cr_amt"] - 200 * jpy) < 1e-3)
    krw = ss["cr_amt"]
    at.selectbox(key="cp_ccy").set_value("USD").run()
    usd_from_krw = ss["cp_amt"]
    check("통화를 USD로 바꾸면 SOFR 변동·ACT/360·분기, 원화 다리는 명목 그대로·관행은 분기 ACT/365",
          ss["cp_kind"] == "float" and ss["cp_dc"] == "ACT/360" and ss["cp_freq"] == 4 and ss["cr_amt"] == krw
          and usd_from_krw > 0 and ss["cr_freq"] == 4 and ss["cr_dc"] == "ACT/365")
    at.number_input(key="cp_amt").set_value(100.0).run()
    check("USD 100백만 -> 원화 다리 (같은 현물 호가로 왕복)", abs(ss["cr_amt"] / 100 * usd_from_krw - krw) < 0.05)
    check("통화를 바꾸면 시장 조건으로 자동 채움 (USD 변동 스프레드 0)", ss["cp_spread"] == 0.0 and ss["cr_rate"] > 0)
    at.radio(key="cp_kind").set_value("fixed").run()
    check("달러 다리를 고정으로 바꾸면 연 1회 지급 (OIS 관행)", ss["cp_freq"] == 1 and ss["cp_dc"] == "ACT/360")
    at.number_input(key="cp_rate").set_value(0.0).run()
    at.number_input(key="mat").set_value(5.0).run()
    button(at, "시장가로 채우기").click().run()
    import json
    usd5 = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["usd_ois"]["5Y"]
    check(f"고정대 고정: USD 고정 다리 = 달러 OIS 5년 시장 금리 ({ss['cp_rate']:.4f} vs {usd5:.4f}%)",
          not at.exception and abs(ss["cp_rate"] - usd5) < 0.005)
    krw_ff = ss["cr_rate"]
    check("고정대 고정: 원화 다리도 시장 금리 (0이나 USD 금리 쪽으로 쏠리지 않음)", 1.0 < krw_ff < usd5)
    button(at, "시장가로 채우기").click().run()
    check("시장가로 채우기는 다시 눌러도 같은 값", ss["cr_rate"] == krw_ff)
    r = {k: ss[k] for k in ("cr_ccy", "cr_amt", "cp_ccy", "cp_amt")}
    button(at, "방향 바꾸기").click().run()
    check("방향 바꾸기: 두 다리 맞바꿈", (ss["cr_ccy"], ss["cr_amt"], ss["cp_ccy"], ss["cp_amt"])
          == (r["cp_ccy"], r["cp_amt"], r["cr_ccy"], r["cr_amt"]))
    at.toggle(key="leg_link").set_value(False).run()
    before = ss["cp_amt"]
    at.number_input(key="cr_amt").set_value(50.0).run()
    check("연동을 끄면 짝 다리는 그대로", ss["cp_amt"] == before)
    at.toggle(key="leg_link").set_value(True).run()
    at.selectbox(key="preset").set_value("USD/KRW 1년 FX 선도 (기업)").run()
    fwd = ss["cr_amt"] / ss["cp_amt"]
    at.number_input(key="cp_amt").set_value(50.0).run()
    check("FX 선도: 외화 금액을 바꾸면 원화 금액은 시장 선도환율로", abs(ss["cr_amt"] / 50.0 - fwd) < 1e-3)
    at.number_input(key="mat").set_value(0.5).run()
    check("FX 선도: 만기를 바꾸면 원화 금액을 그 만기 선도환율로 다시 채움",
          not at.exception and abs(ss["cr_amt"] / 50.0 - fwd) > 1e-3)


def test_irs_booking():
    print("IRS·OIS 부킹: 시장가로 채우기 (스프레드 0, 시장 파 금리)")
    import json
    q = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    at = new_app()
    ss = at.session_state
    at.radio(key="product").set_value("KRWIRS").run()
    at.number_input(key="mat").set_value(5.0).run()
    at.number_input(key="irs_spread").set_value(30.0).run()
    at.number_input(key="irs_rate").set_value(9.0).run()
    button(at, "시장가로 채우기").click().run()
    check(f"원화 IRS 5년: 스프레드 0, 고정금리 = 시장 호가 ({ss['irs_rate']:.4f} vs {q['krw_irs']['5Y']:.4f}%)",
          not at.exception and ss["irs_spread"] == 0.0 and abs(ss["irs_rate"] - q["krw_irs"]["5Y"]) < 0.005)
    at.radio(key="product").set_value("USDOIS").run()
    at.number_input(key="mat").set_value(3.0).run()
    at.number_input(key="irs_rate").set_value(0.0).run()
    button(at, "시장가로 채우기").click().run()
    check(f"달러 OIS 3년: 고정금리 = 시장 호가 ({ss['irs_rate']:.4f} vs {q['usd_ois']['3Y']:.4f}%)",
          not at.exception and abs(ss["irs_rate"] - q["usd_ois"]["3Y"]) < 0.005)


def test_ux_fixes():
    print("사용성 점검 후속: 만기 범위, 금리 형태 변경, 예시 칸, 계산 막힘 안내, 관리자 저장 표시")
    at = new_app()
    ss = at.session_state
    at.selectbox(key="preset").set_value("USD/KRW 5년 CCS (기업)").run()
    at.radio(key="cp_kind").set_value("fixed").run()
    check("달러 다리를 SOFR 변동에서 고정으로 바꾸면 고정금리를 시장 금리로 채움 (0%로 남지 않음)",
          ss["cp_kind"] == "fixed" and ss["cp_rate"] > 1.0)
    for k in ("float", "fixed", "float", "fixed"):   # 숨은 고정금리 칸이 지워진 뒤 다시 고정으로 (KeyError cp_rate)
        at.radio(key="cp_kind").set_value(k).run()
    check("금리 형태를 여러 번 바꿔도 예외 없이 고정금리를 시장 금리로 채움",
          not at.exception and ss["cp_kind"] == "fixed" and ss["cp_rate"] > 1.0)
    at.radio(key="cp_kind").set_value("float").run()
    button(at, "방향 바꾸기").click().run()
    button(at, "시장가로 채우기").click().run()
    check("숨은 칸이 있는 다리를 맞바꾼 뒤 시장가로 채우기도 예외 없음", not at.exception)
    at.radio(key="product").set_value("KRWIRS").run()
    check("상품을 바꾸면 예시 칸은 '직접 입력 중'(빈 값)", ss["preset"] is None and not at.exception)
    at.number_input(key="mat").set_value(31.0).run()
    check("만기 31년: 칸 아래 한국어 오류, 예외 없음",
          not at.exception and any("0.25~30년" in e.value for e in at.error))
    button(at, "계산").click().run()
    check("만기 범위 밖이면 계산하지 않고 결과 영역에 할 일 목록",
          "result" not in ss and any("계산하지 못했습니다" in e.value and "만기" in e.value for e in at.error))
    at.number_input(key="mat").set_value(5.0).run()
    button(at, "계산").click().run()
    check("상대방을 안 고르고 계산: 결과 영역에 목록으로 한 번, 고객 칸에 '고르세요'",
          sum("고객을 고르지 않았습니다" in e.value for e in at.error) == 1
          and any("고객을(를) 고르세요" in c.value for c in at.caption))
    check("IRS 시장가로 채우기는 테두리 버튼", next(b for b in at.button if b.label == "시장가로 채우기").proto.type == "secondary")
    adm = login(new_app())
    button(adm, "삭제").click().run()
    check("아무 상대방도 고르지 않고 삭제: 먼저 고르라는 안내", any("지울 상대방을 먼저" in e.value for e in adm.error))
    num(adm, "세율 (%)").set_value(30.0).run()
    check("사이드바 파라미터를 바꾸면 '저장하지 않은 변경' 표시",
          any("저장하지 않은 변경이 있습니다" in c.value for c in adm.caption))


def test_interbank_break():
    print("은행간 BTB(딜러를 고객으로)와 Mutual Break (M38)")
    at = new_app()
    ss = at.session_state
    at.selectbox(key="preset").set_value("USD/KRW 5년 CCS (기업)").run()
    at.selectbox(key="cl_name").set_value("딜러 B").run()
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    button(at, "계산").click().run()
    check("고객과 헤지 딜러가 같으면 계산하지 않음", "result" not in ss
          and any("같은 상대방" in e.value for e in at.error))
    at.selectbox(key="cl_name").set_value("딜러 D").run()
    check("딜러를 고객으로 고르면 은행간 거래 안내", any("은행간 거래" in c.value for c in at.caption))
    res = calc(at)
    check("은행간 BTB 계산: 고객 = 딜러 D (VM CSA), E/L 없음",
          res["deal"].client.name == "딜러 D" and res["deal"].client.csa.vm and "E/L (고객)" not in res["base"].costs)
    base_net = res["base"].net
    at.radio(key="mb_side").set_value("둘 다").run()
    at.number_input(key="mb_at").set_value(6.0).run()
    button(at, "계산").click().run()
    check("Mutual Break 시점이 만기 이후면 계산하지 않음",
          any("Mutual Break 시점" in e.value for e in at.error))
    at.number_input(key="mb_at").set_value(2.0).run()
    res = calc(at)
    r = res["base"]
    check("Mutual Break 2년 둘 다: 거래에 조항, 결과에 정산 시점",
          res["deal"].mutual_break is not None and res["deal"].mutual_break.side == "both"
          and r.mutual_break is not None and 1.95 <= r.mutual_break["time"] < 2.05)
    check("결과 안내 문장", any(c.value.startswith("Mutual Break: 2년") for c in at.caption))
    check("정산 뒤 자본 0, 순마진이 break 없는 거래보다 크다",
          all(float(v[r.times > 2.2].max()) == 0.0 for v in r.capital.values()) and r.net > base_net)
    at.radio(key="mb_side").set_value("고객 거래").run()
    res = calc(at)
    check("고객 쪽만, 해지 비용 0: 둘 다와 같은 비용", res["base"].costs == r.costs)
    at.selectbox(key="preset").set_value("원화 IRS 5년 (기업, 고정 지급)").run()
    check("예시를 불러오면 Mutual Break는 없음", ss["mb_side"] == "없음")
    check("CCP 헤지: Mutual Break는 고객 거래에만", list(at.radio(key="mb_side").options) == ["없음", "고객 거래"])


def test_brl_nd():
    print("BRL/USD ND 통화스왑·USDBRL NDF (M41·M42)")
    at = new_app()
    ss = at.session_state
    at.selectbox(key="preset").set_value("USD/KRW 5년 CCS (기업)").run()
    nd = next(c for c in at.checkbox if c.key == "nd")
    check("예시(USD/KRW)는 인도 거래, ND 선택 가능", nd.value is False and not nd.disabled)
    nd.check().run()
    res = calc(at)
    check("USD/KRW ND 통화스왑 계산", res["deal"].client_trade.nd and res["deal"].hedge_trade.nd)
    at.selectbox(key="cr_ccy").set_value("BRL").run()
    nd = next(c for c in at.checkbox if c.key == "nd")
    check("BRL을 고르면 ND 고정 (끌 수 없음), 일수 BUS/252·반기·고정",
          nd.value is True and nd.disabled and ss["cr_dc"] == "BUS/252" and ss["cr_freq"] == 2 and ss["cr_kind"] == "fixed")
    check("BRL 고정금리가 시장 조건으로 채워짐 (8~20%)", 8.0 < ss["cr_rate"] < 20.0, )
    check("BRL 다리 명목 = USD 명목 x USDBRL (현물 연동, 4~8)", 4.0 < ss["cr_amt"] / ss["cp_amt"] < 8.0)
    at.selectbox(key="cl_name").set_value("기업 C").run()   # 통화를 바꾸면 상대방이 비워진다
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    res = calc(at)
    ct = res["deal"].client_trade
    check("BRL/USD ND 통화스왑 계산 (BRL 수취, USD 지급)", not at.exception and ct.nd and ct.currencies == {"BRL", "USD"}
          and res["base"].net == res["base"].net)
    at.radio(key="product").set_value("FXFWD").run()
    at.selectbox(key="cl_name").set_value("기업 C").run()
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    check("USDBRL 선도: 경고 없이 BRL·USD 다리", not any("KRW 또는 USD" in w.value for w in at.warning))
    at.number_input(key="fee_fx").set_value(0.01).run()
    check("USDBRL NDF 라인피 단위 = 헤알/달러", any(w.label == "라인피 (헤알/달러)" for w in at.number_input))
    res = calc(at)
    check("USDBRL NDF 계산, 화면 단위 헤알/달러", not at.exception and res["fx_units"][1] == "헤알/달러"
          and res["deal"].client_trade.nd)


def test_product_roundtrip():
    print("상품 CCS -> IRS -> CCS 두 다리 입력 유지 (L-012)")
    at = new_app()
    before = {k: at.session_state[k] for k in ("cr_amt", "cp_amt", "cr_ccy", "cp_ccy", "cr_rate", "cp_rate")}
    at.radio(key="product").set_value("KRWIRS").run()
    check("IRS 화면 예외 없음", not at.exception)
    at.radio(key="product").set_value("USDOIS").run()
    at.radio(key="product").set_value("CCS").run()
    check("CCS 복귀 예외 없음", not at.exception)
    after = {k: at.session_state[k] for k in before}
    check(f"다리 입력 유지 {before['cr_amt']:.1f} {before['cp_ccy']}", after == before)
    check("상품을 바꾸면 상대방이 비워진다", at.session_state["cl_name"] is None and at.session_state["dl_name"] is None)
    next(b for b in at.button if b.label == "계산").click().run()
    check("상대방을 고르지 않으면 계산하지 않고 안내한다",
          "result" not in at.session_state and any("고객을 고르지" in e.value for e in at.error))
    at.selectbox(key="cl_name").set_value("기업 C").run()
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    next(b for b in at.button if b.label == "계산").click().run()
    check("복귀 후 '계산'이 결과를 만든다", not at.exception and "result" in at.session_state
          and at.session_state["result"] is not None)


def test_roles():
    print("역할 분리 (계약 4, 5)")
    at = new_app()
    keys = [w.key for grp in (at.number_input, at.selectbox, at.radio, at.checkbox, at.button, at.text_input,
                              at.select_slider) for w in grp if w.key]
    check("로그인 전 일반 화면에 adm_ key가 없다", not [k for k in keys if k.startswith("adm_")])
    check("로그인 전 일반 화면에 은행 파라미터 입력이 없다", not [w for w in at.number_input if "CET1" in w.label])
    check("고객·헤지 딜러는 마스터 이름으로 고른다 (cl_name, dl_name)",
          "cl_name" in keys and "dl_name" in keys and not [w for w in at.number_input if "PD" in w.label])
    check("일반 화면의 role은 admin이 아니다", at.session_state["role"] != "admin" if "role" in at.session_state else True)
    login(at, "wrong-password")
    check("틀린 비밀번호는 거부", "role" not in at.session_state or at.session_state["role"] != "admin")
    check("틀린 비밀번호 안내가 보인다", any("맞지 않" in e.value for e in at.error))
    login(at)
    check("맞는 비밀번호로 로그인", at.session_state["role"] == "admin")
    check("로그인하면 adm_ 위젯이 생긴다", any(w.key and w.key.startswith("adm_") for w in at.number_input))
    button(at, "로그아웃").click().run()
    check("로그아웃하면 일반 화면으로", ("role" not in at.session_state or at.session_state["role"] != "admin")
          and not [w for w in at.number_input if w.key and w.key.startswith("adm_")])
    with no_secrets_file():
        nosecret = new_app(secret=None)
        check("비밀값이 없어도 일반 화면이 뜬다", not nosecret.exception)
        login(nosecret)
        check("비밀값이 없으면 로그인을 막고 안내한다",
              ("role" not in nosecret.session_state or nosecret.session_state["role"] != "admin")
              and any("설정되지 않았습니다" in w.value for w in nosecret.warning))


def test_admin_save_changes_general():
    print("관리자가 저장한 은행 파라미터가 일반 화면의 계산에 쓰인다")
    at = login(new_app())
    num(at, "CET1 목표비율 (%)").set_value(14.0).run()
    r0 = calc(at)
    check("저장 전에는 계산에 쓰이지 않는다 (기본 13%)", abs(r0["params"].capital_ratio - 0.13) < 1e-12)
    button(at, "마스터·파라미터 저장").click().run()
    check("저장 성공 안내", any("저장했습니다" in s.value for s in at.success))
    check("bank_params.json이 생긴다", (Path(DATA_DIR) / "bank_params.json").exists())
    plog = (Path(DATA_DIR) / "params_log.jsonl").read_text(encoding="utf-8")
    check("변경 이력(params_log.jsonl)에 CET1 0.13 -> 0.14 (L-091)", '"capital_ratio": [0.13, 0.14]' in plog)
    clog = Path(DATA_DIR) / "calc_log.jsonl"
    check("계산할 때마다 calc_log.jsonl에 한 줄 (L-092)", clog.exists() and len(clog.read_text(encoding="utf-8").splitlines()) == 1)
    button(at, "로그아웃").click().run()
    r1 = calc(at)
    check("일반 화면의 params.capital_ratio가 저장한 값 (14%)", abs(r1["params"].capital_ratio - 0.14) < 1e-12)
    fresh = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600).run()
    check("새 세션도 같은 값", abs(calc(fresh)["params"].capital_ratio - 0.14) < 1e-12)
    bad = login(new_app())
    num(bad, "세율 (%)").set_value(99.9).run()
    num(bad, "CET1 목표비율 (%)").set_value(10.0).run()
    button(bad, "마스터·파라미터 저장").click().run()
    check("범위 안의 값은 저장된다 (세율 99.9%)", (Path(DATA_DIR) / "bank_params.json").exists())


def test_master():
    print("거래상대방 마스터 추가·수정·삭제")
    at = new_app()
    names = list(at.selectbox(key="cl_name").options)
    check("마스터 기본은 가명 샘플 (기업 C 포함, 딜러는 고객 목록 맨 뒤: 은행간 BTB)",
          "기업 C" in names and set(names[-2:]) == {"딜러 B", "딜러 D"})
    check("헤지 딜러 목록은 딜러 라인 행", set(at.selectbox(key="dl_name").options) == {"딜러 B", "딜러 D"})
    at = login(at)
    at.text_input(key="adm_m_name").set_value("기업 H").run()
    button(at, "마스터·파라미터 저장").click().run()
    check("새 상대방을 칸에만 적고 저장하면 막고 [추가·수정] 안내",
          any("기업 H" in e.value and "추가·수정" in e.value for e in at.error)
          and not (Path(DATA_DIR) / "counterparties.csv").exists())
    check("막힌 동안에도 칸 아래 안내 표시", any("기업 H" in c.value for c in at.caption))
    at.text_input(key="adm_m_name").set_value("").run()
    check("칸을 비우면 안내가 사라진다", not any("아직 초안에 없습니다" in c.value for c in at.caption))
    at.text_input(key="adm_m_name").set_value("기업 G")
    at.number_input(key="adm_m_pd").set_value(0.5)
    at.selectbox(key="adm_m_sector").set_value("기술·통신").run()
    button(at, "추가·수정").click().run()
    check("추가하고 저장하기 전에는 고객 목록에 안 나온다", "기업 G" not in at.selectbox(key="cl_name").options)
    button(at, "마스터·파라미터 저장").click().run()
    check("마스터 추가·저장 후 cl_name 선택지에 나온다", "기업 G" in at.selectbox(key="cl_name").options)
    check("counterparties.csv가 생긴다", (Path(DATA_DIR) / "counterparties.csv").exists())
    at.selectbox(key="cl_name").set_value("기업 G").run()
    r = calc(at)
    check("그 고객으로 계산한다", r["deal"].client.name == "기업 G" and abs(r["deal"].client.pd - 0.005) < 1e-12)
    at.selectbox(key="adm_m_pick").set_value("기업 C").run()
    check("기존 상대방을 고르면 값이 채워진다", at.number_input(key="adm_m_pd").value == 0.2)
    check("고르기만 하면 막지 않는다 (칸 = 초안)", not any("아직 초안에 없습니다" in c.value for c in at.caption))
    at.number_input(key="adm_m_pd").set_value(0.9).run()
    button(at, "마스터·파라미터 저장").click().run()
    check("기존 상대방 칸을 고치고 [추가·수정] 없이 저장하면 막는다", any("기업 C" in e.value for e in at.error))
    at.selectbox(key="adm_m_pick").set_value("기업 G").run()
    at.selectbox(key="adm_m_pick").set_value("기업 C").run()
    check("다시 고르면 칸이 초안 값으로 돌아가 안내가 사라진다",
          at.number_input(key="adm_m_pd").value == 0.2 and not any("아직 초안에 없습니다" in c.value for c in at.caption))
    at.selectbox(key="adm_m_grade").set_value("투기등급·무등급")
    at.number_input(key="adm_m_pd").set_value(0.8).run()
    button(at, "추가·수정").click().run()
    button(at, "마스터·파라미터 저장").click().run()
    at.selectbox(key="cl_name").set_value("기업 C").run()
    c = calc(at)["deal"].client
    check("수정한 등급·PD가 계산에 쓰인다 (PD 0.8%)", abs(c.pd - 0.008) < 1e-12)
    at.selectbox(key="adm_m_pick").set_value("기업 G").run()
    button(at, "삭제").click().run()
    button(at, "마스터·파라미터 저장").click().run()
    check("삭제 후 고객 목록에서 사라진다", "기업 G" not in at.selectbox(key="cl_name").options)
    at.text_input(key="adm_m_name").set_value("").run()
    button(at, "추가·수정").click().run()
    check("이름 없는 행은 거부", any("이름" in e.value for e in at.error))


def test_master_rename():
    print("관리자: 이름 변경 시 열 승계, RW 방식·매출·VM 통화 입력 (L-053, L-057)")
    new_app()   # 데이터 폴더를 비운다
    seed = ("name,grade,pd_pct,csa,dealer_line,credit_rw_pct,ba_cva_sector,vm_ccy,rw_method,sales_eok,note\n"
            "기업 I,투자등급,0.5,VM,N,0,기술·통신,,IRB,1200,비고I\n"
            "딜러 K,투자등급,0.0,VM+IM,Y,20,금융기관(정부보증 금융 포함),KRW,고정,,\n")
    (Path(DATA_DIR) / "counterparties.csv").write_text(seed, encoding="utf-8-sig")
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600)
    at.secrets["admin_password"] = ADMIN_PW
    at = login(at.run())
    at.selectbox(key="adm_m_pick").set_value("기업 I").run()
    check("IRB 행을 고르면 RW 방식·매출이 채워진다", at.selectbox(key="adm_m_rwm").value == "IRB"
          and at.text_input(key="adm_m_sales").value == "1200")
    at.text_input(key="adm_m_name").set_value("기업 I2").run()
    button(at, "추가·수정").click().run()
    button(at, "마스터·파라미터 저장").click().run()
    rows = {r.split(",")[0]: r.split(",") for r in (Path(DATA_DIR) / "counterparties.csv").read_text(
        encoding="utf-8-sig").splitlines()[1:]}
    check("이름을 바꾸면 옛 행은 교체되고 새 행이 IRB·매출·비고를 이어받는다",
          "기업 I" not in rows and rows["기업 I2"][8] == "IRB" and rows["기업 I2"][9] == "1200"
          and rows["기업 I2"][-1] == "비고I")
    at.selectbox(key="adm_m_pick").set_value("딜러 K").run()
    check("KRW VM 딜러를 고르면 VM 통화가 채워진다", at.selectbox(key="adm_m_vm").value == "KRW")
    at.selectbox(key="adm_m_pick").set_value("기업 I2").run()
    at.text_input(key="adm_m_sales").set_value("abc").run()
    button(at, "추가·수정").click().run()
    check("매출이 숫자가 아니면 거부", any("매출" in e.value for e in at.error))
    at.text_input(key="adm_m_sales").set_value("1200")
    at.text_input(key="adm_m_name").set_value("딜러 K").run()
    button(at, "추가·수정").click().run()
    check("다른 행과 같은 이름으로 바꾸면 거부", any("이미 있습니다" in e.value for e in at.error))


def test_no_vm_csa_tag():
    print("마스터 꼬리표 [VM CSA 없음]은 상대방 선택 경고에 뜬다 (L-040 후속)")
    new_app()
    seed = ("name,grade,pd_pct,csa,dealer_line,credit_rw_pct,ba_cva_sector\n"
            "기업 C,투자등급,0.2,없음,N,100,소재·에너지·산업재·농업·제조·광업\n"
            "딜러 N [VM CSA 없음],투자등급,0.0,없음,Y,20,금융기관(정부보증 금융 포함)\n"
            "딜러 B,투자등급,0.0,VM+IM,Y,20,금융기관(정부보증 금융 포함)\n")
    (Path(DATA_DIR) / "counterparties.csv").write_text(seed, encoding="utf-8-sig")
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600)
    at.run()
    at.selectbox(key="preset").set_value("USD/KRW 5년 CCS (기업)").run()
    at.selectbox(key="cl_name").set_value("기업 C").run()
    at.selectbox(key="dl_name").set_value("딜러 N [VM CSA 없음]").run()
    check("헤지 딜러가 VM CSA 없음이면 '무담보로 계산' 경고", any("VM CSA 없음" in w.value and "무담보" in w.value for w in at.warning))
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    check("꼬리표가 없으면 그 경고는 없다", not any("VM CSA 없음" in w.value for w in at.warning))


def test_default_grade():
    print("부도 등급(PD 100%) 상대방은 거래불가, 계산 막음 (M25, L-060)")
    new_app()
    seed = ("name,grade,pd_pct,csa,dealer_line,credit_rw_pct,ba_cva_sector\n"
            "기업 D,투기등급·무등급,100,없음,N,100,소재·에너지·산업재·농업·제조·광업\n"
            "딜러 B,투자등급,0.0,VM+IM,Y,50,금융기관(정부보증 금융 포함)\n")
    (Path(DATA_DIR) / "counterparties.csv").write_text(seed, encoding="utf-8-sig")
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600)
    at.run()
    at.selectbox(key="preset").set_value("USD/KRW 5년 CCS (기업)").run()
    at.selectbox(key="cl_name").set_value("기업 D").run()
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    check("부도 등급 고객을 고르면 거래불가 표시", any("거래불가" in e.value for e in at.error))
    button(at, "계산").click().run()
    check("계산이 막히고 결과가 없다", "result" not in at.session_state and not at.exception
          and any("거래불가" in e.value and "PD 100%" in e.value for e in at.error))
    from linefee.pricing import UntradableError, run
    from linefee.trade import CSA, Counterparty, Leg, Trade, build_deal
    from linefee.market import load
    m = load()
    tr = Trade([Leg("KRW", 1e8 * m.spot_quote["USD"], "receive", rate=0.03, freq=4),
                Leg("USD", 1e8, "pay", kind="float", freq=4, day_count="ACT/360")], 1.0)
    d = build_deal(tr, Counterparty("기업 D", 1.0, 0.07, pd=1.0), Counterparty("딜러", 0.5, 0.05, csa=CSA(vm=True)))
    try:
        run(d, m, BankParams(n_paths=200))
        check("엔진도 PD 100%면 오류", False)
    except UntradableError as e:
        check("엔진도 PD 100%면 명확한 오류 (UntradableError)", "PD 100%" in str(e))


def test_ccf_reference():
    print("여신환산율 참고 표시 (L-088): 로컬 표가 있을 때만")
    import openpyxl
    at = new_app()
    calc(at)
    check("표가 없으면 참고 표시가 없다", not any("여신환산율" in c.value for c in at.caption))
    wb = openpyxl.Workbook()   # 가명 값 (은행 표 값이 아님)
    ws = wb.active
    ws.append([None, "표", None])
    ws.append([None, "1년 이하", "2년 이하", "3년 이하", "5년 이하", "10년 이하", "10년 초과"])
    ws.append([None, "금리", 0.01, 0.02, 0.03, 0.04, 0.05, 0.06])
    ws.append([None, "외환", 0.07, 0.07, 0.08, 0.09, 0.10, 0.11])
    wb.save(Path(DATA_DIR) / "여신환산율.xlsx")
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600)
    at.secrets["admin_password"] = ADMIN_PW
    at.run()
    res = calc(at)
    caps = [c.value for c in at.caption if "여신환산율" in c.value]
    check("표가 있으면 한도 사용액 참고가 보인다", len(caps) == 1 and "참고" in caps[0])
    cu = res["ccf"]
    check("외환 행, 사용액 = 환산율 x 명목 + 양의 시가", cu["row"] == "외환" and abs(
        cu["total"] - (cu["rate"] * cu["notional"] + cu["positive_mv"])) < 1)


def test_callable_ui():
    print("콜러블 (M31): 달러 SOFR 제로 콜러블 예금, BTB")
    from linefee.market import SWPT_SNAPSHOT
    if not SWPT_SNAPSHOT.exists():
        print("  (건너뜀: 스왑션 변동성 파일 없음)")
        return
    at = new_app()
    at.radio(key="product").set_value("USDOIS").run()
    at.number_input(key="mat").set_value(10.0).run()
    at.checkbox(key="call_on").check().run()
    check("콜러블 화면 예외 없음", not at.exception)
    check("콜러블은 CCP 헤지가 없다", "CCP" not in at.radio(key="irs_hedge").options)
    at.radio(key="call_form").set_value("예금").run()
    at.radio(key="call_kind").set_value("제로").run()
    check("콜 반영 파 금리가 채워진다", 0.5 < at.session_state["irs_rate"] < 20)
    at.selectbox(key="cl_name").set_value("기업 C").run()
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    res = calc(at)
    r = res["base"]
    check("예금 고객은 신용·CVA 자본과 E/L이 없다",
          not any(k.startswith(("KVA (고객", "E/L (고객")) for k in r.costs))
    check("콜 확률을 보여준다", r.call is not None and 0 < r.call["prob"][-1] <= 1
          and any("콜러블: 콜일" in c.value for c in at.caption))
    # 콜일 0개 (L-119): 5년 분기 거래에 콜 금지 4.9년, 연 1회 콜이면 콜 가능한 지급일이 없다
    at = new_app()
    at.radio(key="product").set_value("KRWIRS").run()
    at.number_input(key="mat").set_value(5.0).run()
    at.checkbox(key="call_on").check().run()
    at.number_input(key="call_first").set_value(4.9).run()
    at.selectbox(key="cl_name").set_value("기업 C").run()
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    button(at, "계산").click().run()
    check("콜 금지 4.9년 / 만기 5년(연 1회 콜): 오류가 뜨고 계산하지 않는다",
          not at.exception and "result" not in at.session_state
          and any("콜 가능한 지급일이 없음" in e.value for e in at.error))


def test_bond_collateral():
    print("채권 VM 담보 (M37): 마스터 편집·파라미터·계산 결과")
    at = login(new_app())
    # (a) 관리자 마스터 편집: VM 담보 종류 선택, 표의 VM 담보 칸, 저장 파일 11열
    at.text_input(key="adm_m_name").set_value("보험사 H")
    at.selectbox(key="adm_m_csa").set_value("VM")
    at.number_input(key="adm_m_rw").set_value(30.0)
    at.selectbox(key="adm_m_sector").set_value("금융기관(정부보증 금융 포함)")
    at.selectbox(key="adm_m_coll").set_value("채권").run()
    button(at, "추가·수정").click().run()
    tbl = next(d.value for d in at.dataframe if "VM 담보" in d.value.columns)
    check("표에 VM 담보 칸, 보험사 H는 채권, CSA 없음 행은 빈 칸",
          tbl.set_index("이름").loc["보험사 H", "VM 담보"] == "채권" and tbl.set_index("이름").loc["기업 C", "VM 담보"] == "")
    at.text_input(key="adm_m_name").set_value("기업 X")
    at.selectbox(key="adm_m_csa").set_value("없음").run()
    at.selectbox(key="adm_m_coll").set_value("채권").run()
    button(at, "추가·수정").click().run()
    check("CSA 없음 + 채권은 거부", any("채권 담보는 CSA가 VM 또는 VM+IM일 때만" in e.value for e in at.error))
    # (b) 사이드바 채권 VM 담보차감률
    check("채권 VM 담보차감률 기본 0%, 조달 스프레드 칸은 없다", num(at, "채권 VM 담보차감률 (%)").value == 0.0
          and not any("채권 담보 조달" in w.label for w in at.number_input))
    num(at, "채권 VM 담보차감률 (%)").set_value(5.0).run()
    button(at, "마스터·파라미터 저장").click().run()
    check("거부된 입력(기업 X)이 칸에 남아 있으면 저장을 막는다", any("기업 X" in e.value for e in at.error)
          and not (Path(DATA_DIR) / "counterparties.csv").exists())
    at.text_input(key="adm_m_name").set_value("").run()
    button(at, "마스터·파라미터 저장").click().run()
    hdr = (Path(DATA_DIR) / "counterparties.csv").read_text(encoding="utf-8-sig").splitlines()
    cols = hdr[0].split(",")
    check("저장 파일 11열, 맨 끝 vm_collateral, 보험사 H 채권", len(cols) == 11 and cols[-1] == "vm_collateral"
          and any(l.startswith("보험사 H,") and l.endswith(",채권") for l in hdr[1:]))
    from ui import store
    sp = store.load_params()
    check("채권 담보차감률 저장·다시 읽기 (5%)", abs(sp.bond_vm_haircut - 0.05) < 1e-12)
    fresh = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600)
    fresh.secrets["admin_password"] = ADMIN_PW
    fresh = login(fresh.run())
    check("새 세션 사이드바에 저장한 값", num(fresh, "채권 VM 담보차감률 (%)").value == 5.0)
    fresh.selectbox(key="adm_m_pick").set_value("보험사 H").run()
    check("보험사 H를 고르면 VM 담보 종류가 채권으로 채워진다", fresh.selectbox(key="adm_m_coll").value == "채권")
    # (c) 임시 마스터의 채권 고객으로 계산
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=600)
    at.secrets["admin_password"] = ADMIN_PW
    at.run()
    at.selectbox(key="preset").set_value("USD/KRW 5년 CCS (기업)").run()
    at.selectbox(key="cl_name").set_value("보험사 H").run()
    at.selectbox(key="dl_name").set_value("딜러 B").run()
    check("고객 캡션 'CSA: VM (채권 담보)'", any(c.value.startswith("CSA: VM (채권 담보)") for c in at.caption))
    res = calc(at)
    r = res["base"]
    check("계산에 채권 CSA·저장한 차감률", res["deal"].client.csa.vm_collateral == "bond"
          and abs(r.params.bond_vm_haircut - 0.05) < 1e-12)
    check("채권 고객: E/L 없음, 채권 전용 비용 항목 없음", "E/L (고객)" not in r.costs
          and not any("채권" in k for k in r.costs))
    from dataclasses import replace as _rep
    from linefee.market import load as _load
    from linefee.pricing import run as _run
    from linefee.trade import CSA as _CSA
    d = res["deal"]
    ru = _run(_rep(d, client=_rep(d.client, csa=_CSA())), _load(), r.params)
    check("화면 계산의 FVA (조달) = 같은 거래 무담보 고객 (조달은 무담보와 같음)",
          r.costs["FVA (조달)"] == ru.costs["FVA (조달)"])
    check("파라미터 요약에 채권 VM 담보차감률", any("채권 VM 담보차감률 5.0%" in c.value for c in at.caption))


def test_validate_params():
    print("BankParams.problems (L-013)")
    check("기본값은 문제 없음", BankParams().problems() == [])
    check("세율 100% 거부", BankParams(tax_rate=1.0).problems() != [])
    check("세율 -1% 거부", BankParams(tax_rate=-0.01).problems() != [])
    check("한계계수 음수 거부", BankParams(ba_cva_marginal_factor=-0.1).problems() != [])
    check("변동성 배수 음수 거부", BankParams(rate_vol_scale=-1.0).problems() != [])
    check("kappa 음수는 검사하지 않음", BankParams(rate_mean_reversion=-0.05).problems() == [])
    check("채권 VM 담보차감률 100% 거부 (M37)", BankParams(bond_vm_haircut=1.0).problems() != [])


if __name__ == "__main__":
    if not SNAPSHOT.exists():   # 스냅샷은 로컬 전용: 트레이스백 대신 안내하고 멈춘다 (L-071)
        sys.exit(snapshot_guide(SNAPSHOT))
    try:
        new_app()
    except FileNotFoundError as e:   # 스냅샷은 로컬 전용
        sys.exit(str(e))
    test_validate_params()
    test_ccf_reference()
    test_product_roundtrip()
    test_brl_nd()
    test_interbank_break()
    test_leg_booking()
    test_irs_booking()
    test_ux_fixes()
    test_callable_ui()
    test_param_ranges()
    test_roles()
    test_admin_save_changes_general()
    test_master()
    test_master_rename()
    test_no_vm_csa_tag()
    test_default_grade()
    test_bond_collateral()
    print("실패: " + (", ".join(FAILS) if FAILS else "없음"))
    sys.exit(1 if FAILS else 0)
