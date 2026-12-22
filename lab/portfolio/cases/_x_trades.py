"""교차 실험 X1~X16 공유 거래 (북 고정, 고객만 바꿈). 사례가 아니다: run_cases는 cases/[a-z]*.py만 읽으므로 '_'로 시작하는
이 모듈은 사례로 읽히지 않는다. 사례 파일(x_*.py)은 여기서 BOOK·NEW·EXTRA를 가져와 쓴다 (run_cases의 이름 겹침 검사는
같은 객체인지 보므로, 네 고객 사례가 같은 튜플을 공유해야 한다).

방향: 모든 정방향 거래는 당행 원화 수취 / 외화 지급 (통화스왑 recv_krw=True, 선도 bank_buys_fx=False, 감독 델타 -1).
  공사형 외화채 스왑 방향이다. 보험사·일반기업에게는 반사실(같은 북을 고객만 바꿔 준다).
기존 거래: seasoned / seasoned_fwd (체결일 실제 시장 par, 체결일 환율 원금). 신규: 오늘 시장가 (외화 쿠폰 시장 par).
규모: 거래당 1,000만~2,000만달러, 북 합 6,000만달러(약 800억원). 원가는 명목에 1차 동차라 비율은 규모와 무관하다.

북 유형 (오늘 = golden 2026-12-11, 원/달러 약 1,328원):
  ① LONG   (북 X_L_*, 신규 X_NEW_L15): USD 10년 2,000만(2022-10-21, 1,440원, 잔존 5.83년) + USD 10년 2,000만(2024-12-27, 1,471원,
             잔존 8.08년) + USD 7년 2,000만(2026-06-15, 1,515원, 잔존 6.5년). 명목 가중 유효만기 약 6.8년.
             시가 추정: 환율분 +88억 + 금리분 약 +10~+20억 = 약 +100억 (원화 명목의 약 +11%, 당행 유리).
             신규: USD 15년 2,000만달러 같은 방향.
  ② SHORT  (북 X_S_*, 신규 X_NEW_S1Y): USD 선도 1,500만(2026-06 1년물, 잔존 0.5년) + 1,500만(2026-06 2년물, 잔존 1.5년)
             + 1,000만(2025-06 2년물, 잔존 0.5년) + USD 통화스왑 1,000만(2024-12 3년, 잔존 1.08년) + 1,000만(2026-06 3년, 잔존 2.5년).
             명목 가중 유효만기 약 1.18년. 시가 추정 약 +80~+90억 (원화 명목의 약 +10%, 당행 유리).
             신규: USD 1년 선도 2,000만달러 같은 방향 (1.0년 < 1.18년).
  ③ REVSAME (북 = ①, 신규 X_NEW_RU7): 반대 방향 USD 7년 2,000만달러 (당행 원화 지급 / USD 수취). 7년 ≈ 북 유효만기 6.8년이라
             유효만기 효과를 거의 중립으로 두고 방향만 본다.
  ④ REV3RD (북 = ①, 신규 X_NEW_RJ7): 반대 방향 JPY 7년, 2,000만달러 상당 엔화 (당행 원화 지급 / JPY 수취). ③과 북·만기·원화 규모가
             같고 통화쌍만 다르다.
"""
from lab.portfolio.common import ccs, fxfwd, seasoned, seasoned_fwd

M = 1e4   # 만달러


def _old_ccs(notional, day, mat, label):
    return (f"기존 USD/KRW {mat}년 {label}, {day} 체결 par (당행 원화 수취 / USD 지급)",
            lambda m: seasoned(m, "USD", notional, day, mat, recv_krw=True))


def _old_fwd(notional, day, mat, label):
    return (f"기존 USD {mat}년물 선도 {label} 매도, {day} 체결 (당행 USD 지급 / 원화 수취)",
            lambda m: seasoned_fwd(m, "USD", notional, day, mat, bank_buys_fx=False))


TRADES = {
    # ① 장기 정방향 북 (③·④도 같은 북)
    "X_L_U10_2210": _old_ccs(2000 * M, "2022-10-21", 10, "2,000만달러 (1,440원)"),
    "X_L_U10_2412": _old_ccs(2000 * M, "2024-12-27", 10, "2,000만달러 (1,471원)"),
    "X_L_U7_2606": _old_ccs(2000 * M, "2026-06-15", 7, "2,000만달러 (1,515원)"),
    # ② 단기 정방향 북
    "X_S_F1_2606": _old_fwd(1500 * M, "2026-06-15", 1, "1,500만달러 (1,515원 시기, 잔존 6개월)"),
    "X_S_F2_2606": _old_fwd(1500 * M, "2026-06-15", 2, "1,500만달러 (1,515원 시기, 잔존 18개월)"),
    "X_S_F2_2506": _old_fwd(1000 * M, "2025-06-16", 2, "1,000만달러 (1,359원 시기, 잔존 6개월)"),
    "X_S_U3_2412": _old_ccs(1000 * M, "2024-12-27", 3, "1,000만달러 (1,471원, 잔존 13개월)"),
    "X_S_U3_2606": _old_ccs(1000 * M, "2026-06-15", 3, "1,000만달러 (1,515원, 잔존 30개월)"),
    # 신규 (오늘 시장가)
    "X_NEW_L15": ("신규 USD/KRW 15년 2,000만달러, 오늘 시장가 (당행 원화 수취 / USD 지급, 외화 쿠폰 시장 par)",
                  lambda m: ccs(m, "USD", 2000 * M, 15, recv_krw=True, fgn_rate="market")),
    "X_NEW_S1Y": ("신규 USD 1년 선도 2,000만달러 매도, 오늘 시장가 (당행 USD 지급 / 원화 수취)",
                  lambda m: fxfwd(m, "USD", 2000 * M, 1.0, bank_buys_fx=False)),
    "X_NEW_RU7": ("신규 반대 방향 USD/KRW 7년 2,000만달러, 오늘 시장가 (당행 원화 지급 / USD 수취, 외화 쿠폰 시장 par)",
                  lambda m: ccs(m, "USD", 2000 * M, 7, recv_krw=False, fgn_rate="market")),
    "X_NEW_RJ7": ("신규 반대 방향 JPY/KRW 7년, 2,000만달러 상당 엔화, 오늘 시장가 (당행 원화 지급 / JPY 수취, 외화 쿠폰 시장 par)",
                  lambda m: ccs(m, "JPY", 2000 * M * m.spot_quote["USD"] / m.spot_quote["JPY"], 7, recv_krw=False,
                                fgn_rate="market")),
}

BOOK_LONG = ["X_L_U10_2210", "X_L_U10_2412", "X_L_U7_2606"]
BOOK_SHORT = ["X_S_F1_2606", "X_S_F2_2606", "X_S_F2_2506", "X_S_U3_2412", "X_S_U3_2606"]

TYPES = {   # 유형 -> (북, 신규, 제목)
    "long": (BOOK_LONG, "X_NEW_L15", "① 장기 정방향 북(USD 10·10·7년, 시가 +) + 같은 방향 USD 15년"),
    "short": (BOOK_SHORT, "X_NEW_S1Y", "② 단기 정방향 북(USD 선도 3 + 3년 통화스왑 2, 시가 +) + 같은 방향 USD 1년 선도"),
    "revsame": (BOOK_LONG, "X_NEW_RU7", "③ ① 북 + 반대 방향 USD 7년 (같은 통화쌍)"),
    "rev3rd": (BOOK_LONG, "X_NEW_RJ7", "④ ① 북 + 반대 방향 JPY 7년 (제3통화)"),
}


def case(cid: str, kind: str, client: str) -> tuple[dict, dict]:
    """(CASE, EXTRA). 같은 유형의 네 사례는 북·신규가 완전히 같고 client만 다르다."""
    book, new, title = TYPES[kind]
    names = book + [new]
    return ({"id": cid, "title": f"{title}, {client}: 증분 vs 건별", "kind": "incremental", "client": client,
             "book": list(book), "new": new},
            {n: TRADES[n] for n in names})
