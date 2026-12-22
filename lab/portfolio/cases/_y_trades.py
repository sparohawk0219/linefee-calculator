"""후속 실험 Y1~Y30 공유 거래와 사례 구성 (F1~F4). 사례가 아니다: run_cases는 cases/[a-z]*.py만 읽는다.
교차 실험(_x_trades) 거래는 같은 객체를 다시 쓴다 (run_cases 이름 겹침 검사는 같은 객체인지 본다). I 사례 거래는 i_new5_bond에서 가져온다.

F1 시가 부호 (거울 북): 교차 북 ①~④의 모든 거래를 Trade.mirrored()로 다리 방향만 뒤집는다 (쿠폰·명목·지급일 그대로,
  당행 USD 수취 / 원화 지급 = 보험사 방향). 거울 거래의 가치 경로는 정확히 -V다. 기존 북 시가: ① 약 -103억(원화 명목 -11.6%), ② 약 -86억(-10%).
  같은 방향으로 저환율기 체결해서는 -10%를 만들 수 없다 (2022-02 7년 -8.2%, 10년 -4.6%가 최저: 체결일 금리분이 환율분을 상쇄).
  대가: 시가 부호와 캐리(기대가치 흐름) 부호가 함께 뒤집힌다. 두 요인을 이 설계로는 나눌 수 없다.
F2 무담보 vs VM(h 0): 보험사 채권 VM의 기준은 h 0(M37, 질권이라 낸 채권은 잃지 않음, 적격담보 금액에 차감률 반영)이고 계산상 보험D현금과 같다.
  교차 ① 북 + USD 15년, 교차 ① 북 + 같은 방향 1년 선도, I북 + 같은 방향 1년 선도 2억달러, F3 같은 만기 북(2,000만) + 6.5년을 모두 보험D현금으로.
F3 같은 만기·같은 통화·같은 방향: 2026-06-15 체결 USD 7년(잔존 6.5년, 시가 +17%) 한 건 북 + 신규 USD 6.5년.
  시가 +: 북 명목 500만 / 2,000만 / 4,000만 / 8,000만달러, 거울(-17%): 500만 / 1,000만 / 2,000만 / 8,000만달러. 신규 2,000만달러. 유효만기가 매 시점 정확히 같아 유효만기 몫이 0이다.
F4 제3통화 정방향: 교차 ① 북 + JPY 15년, 교차 ② 북 + JPY 1년 선도 (같은 방향, 2,000만달러 상당).
변경 (2026-12-22, 정식 계산 전): 보험사 VM 기준을 h 0(보험D현금)으로 바꾸고 h 2%·6% 변형과 264.나 상한(F5)을 뺐다. 줄어든 사례는 F3에 더했다.
"""
from lab.portfolio.cases import _x_trades as X
from lab.portfolio.cases.i_ladder_bond import BOOK as I_BOOK
from lab.portfolio.common import ccs, fxfwd, seasoned

M = 1e4   # 만달러


def _jpy(m, usd):
    return usd * m.spot_quote["USD"] / m.spot_quote["JPY"]


def _mirror(src: tuple, label: str) -> tuple:
    """거울 거래: 원 거래의 모든 다리 방향만 뒤집는다 (Trade.mirrored, 쿠폰·명목·지급일 그대로). 가치 경로가 정확히 -V.
    ccs(recv_krw=False)로 다시 만들면 par_client가 당행 수취 다리(USD) 쿠폰을 풀어 원화 쿠폰이 3%로 남고 정확한 거울이 아니다."""
    return (f"거울: {label}", lambda m: src[1](m).mirrored())


def _f3(notional, label):
    return (f"F3 기존 USD/KRW 7년 {label}, 2026-06-15 체결 par, 잔존 6.5년 (당행 원화 수취 / USD 지급, 시가 +)",
            lambda m: seasoned(m, "USD", notional, "2026-06-15", 7, recv_krw=True))


_F3P = {"Y_F3P_005": _f3(500 * M, "500만달러"), "Y_F3P_010": _f3(1000 * M, "1,000만달러"), "Y_F3P_020": _f3(2000 * M, "2,000만달러"),
        "Y_F3P_040": _f3(4000 * M, "4,000만달러"), "Y_F3P_080": _f3(8000 * M, "8,000만달러")}
_F3NEW_P = ("F3 신규 USD/KRW 6.5년 2,000만달러, 오늘 시장가 (당행 원화 수취 / USD 지급, 외화 쿠폰 시장 par)",
            lambda m: ccs(m, "USD", 2000 * M, 6.5, recv_krw=True, fgn_rate="market"))
XT = X.TRADES


TRADES = {
    # F1 거울 ① 북 (③·④도 같은 북)
    "Y_ML_U10_2210": _mirror(XT["X_L_U10_2210"], "USD 10년 2,000만달러 2022-10-21 체결 (당행 USD 수취)"),
    "Y_ML_U10_2412": _mirror(XT["X_L_U10_2412"], "USD 10년 2,000만달러 2024-12-27 체결 (당행 USD 수취)"),
    "Y_ML_U7_2606": _mirror(XT["X_L_U7_2606"], "USD 7년 2,000만달러 2026-06-15 체결 (당행 USD 수취)"),
    # F1 거울 ② 북
    "Y_MS_F1_2606": _mirror(XT["X_S_F1_2606"], "USD 1년물 선도 1,500만달러 매입 2026-06-15 체결 (잔존 6개월)"),
    "Y_MS_F2_2606": _mirror(XT["X_S_F2_2606"], "USD 2년물 선도 1,500만달러 매입 2026-06-15 체결 (잔존 18개월)"),
    "Y_MS_F2_2506": _mirror(XT["X_S_F2_2506"], "USD 2년물 선도 1,000만달러 매입 2025-06-16 체결 (잔존 6개월)"),
    "Y_MS_U3_2412": _mirror(XT["X_S_U3_2412"], "USD 3년 1,000만달러 2024-12-27 체결 (당행 USD 수취, 잔존 13개월)"),
    "Y_MS_U3_2606": _mirror(XT["X_S_U3_2606"], "USD 3년 1,000만달러 2026-06-15 체결 (당행 USD 수취, 잔존 30개월)"),
    # F1 거울 신규 (오늘 시장가)
    "Y_MNEW_L15": _mirror(XT["X_NEW_L15"], "신규 USD/KRW 15년 2,000만달러 (당행 USD 수취 / 원화 지급, X_NEW_L15의 거울)"),
    "Y_MNEW_S1Y": _mirror(XT["X_NEW_S1Y"], "신규 USD 1년 선도 2,000만달러 매입 (당행 USD 수취, X_NEW_S1Y의 거울)"),
    "Y_MNEW_RU7": _mirror(XT["X_NEW_RU7"], "거울 북의 역방향: 신규 USD/KRW 7년 2,000만달러 (당행 원화 수취 / USD 지급, X_NEW_RU7의 거울)"),
    "Y_MNEW_RJ7": _mirror(XT["X_NEW_RJ7"], "거울 북의 역방향 제3통화: 신규 JPY/KRW 7년 2,000만달러 상당 (당행 원화 수취 / JPY 지급, X_NEW_RJ7의 거울)"),
    # F2 보험사 현실 조합: I북(당행 USD 수취) + 같은 방향 1년 선도
    "Y_NEW_IF1Y": ("신규 USD 1년 선도 2억달러 매입, 오늘 시장가 (당행 USD 수취 / 원화 지급, 보험사 해외채 헤지 단기 보강)",
                   lambda m: fxfwd(m, "USD", 2e8, 1.0, bank_buys_fx=True)),
    # F3 같은 만기 북 (한 건) + 같은 만기 신규
    **_F3P,
    **{n.replace("Y_F3P_", "Y_F3M_"): _mirror(v, v[0].replace("(당행 원화 수취 / USD 지급, 시가 +)", "(당행 USD 수취 / 원화 지급, 시가 -)"))
       for n, v in _F3P.items()},
    "Y_F3NEW_P": _F3NEW_P,
    "Y_F3NEW_M": _mirror(_F3NEW_P, "F3 신규 USD/KRW 6.5년 2,000만달러 (당행 USD 수취 / 원화 지급, Y_F3NEW_P의 거울)"),
    # F4 제3통화 정방향 신규 (교차 북과 같은 방향: 당행 원화 수취 / 외화 지급)
    "Y_NEW_J15": ("신규 JPY/KRW 15년, 2,000만달러 상당 엔화, 오늘 시장가 (당행 원화 수취 / JPY 지급, 외화 쿠폰 시장 par)",
                  lambda m: ccs(m, "JPY", _jpy(m, 2000 * M), 15, recv_krw=True, fgn_rate="market")),
    "Y_NEW_JF1Y": ("신규 JPY 1년 선도, 2,000만달러 상당 엔화 매도, 오늘 시장가 (당행 JPY 지급 / 원화 수취)",
                   lambda m: fxfwd(m, "JPY", _jpy(m, 2000 * M), 1.0, bank_buys_fx=False)),
}

MBOOK_LONG = ["Y_ML_U10_2210", "Y_ML_U10_2412", "Y_ML_U7_2606"]
MBOOK_SHORT = ["Y_MS_F1_2606", "Y_MS_F2_2606", "Y_MS_F2_2506", "Y_MS_U3_2412", "Y_MS_U3_2606"]

from lab.portfolio.cases.i_ladder_bond import EXTRA as _I1   # noqa: E402

POOL = {**X.TRADES, **_I1, **TRADES}

SETS = {   # 구성 -> (북, 신규, 제목)
    "m_long": (MBOOK_LONG, "Y_MNEW_L15", "F1 거울 ① 장기 북(시가 -) + 같은 방향 USD 15년"),
    "m_short": (MBOOK_SHORT, "Y_MNEW_S1Y", "F1 거울 ② 단기 북(시가 -) + 같은 방향 USD 1년 선도"),
    "m_revsame": (MBOOK_LONG, "Y_MNEW_RU7", "F1 거울 ③ 장기 북(시가 -) + 역방향 USD 7년"),
    "m_rev3rd": (MBOOK_LONG, "Y_MNEW_RJ7", "F1 거울 ④ 장기 북(시가 -) + 역방향 JPY 7년"),
    "x_long": (X.BOOK_LONG, "X_NEW_L15", "F2 교차 ① 장기 북(시가 +) + 같은 방향 USD 15년"),
    "long_fwd": (X.BOOK_LONG, "X_NEW_S1Y", "F2 교차 ① 장기 북(시가 +) + 같은 방향 USD 1년 선도"),
    "i_fwd": (I_BOOK, "Y_NEW_IF1Y", "F2 I북(보험사 10건, 시가 -2,163억) + 같은 방향 USD 1년 선도 2억달러"),
    **{f"f3p_{k}": (["Y_F3P_" + k], "Y_F3NEW_P", f"F3 같은 만기 북 {int(k) * 100 if int(k) < 10 else int(k) * 100:,}만달러(시가 +17%) + 신규 6.5년 2,000만")
       for k in ("005", "010", "020", "040", "080")},
    **{f"f3m_{k}": (["Y_F3M_" + k], "Y_F3NEW_M", f"F3 거울 같은 만기 북 {int(k) * 100:,}만달러(시가 -17%) + 신규 6.5년 2,000만")
       for k in ("005", "010", "020", "040", "080")},
    "j_long": (X.BOOK_LONG, "Y_NEW_J15", "F4 교차 ① USD 장기 북(시가 +) + 같은 방향 JPY 15년 (제3통화)"),
    "j_short": (X.BOOK_SHORT, "Y_NEW_JF1Y", "F4 교차 ② USD 단기 북(시가 +) + 같은 방향 JPY 1년 선도 (제3통화)"),
}


def case(cid: str, kind: str, client: str) -> tuple[dict, dict]:
    """(CASE, EXTRA). 같은 구성의 사례는 북·신규가 완전히 같고 client만 다르다."""
    book, new, title = SETS[kind]
    return ({"id": cid, "title": f"{title}, {client}: 증분 vs 건별", "kind": "incremental", "client": client,
             "book": list(book), "new": new},
            {n: POOL[n] for n in book + [new]})
