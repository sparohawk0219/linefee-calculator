"""사례 P6. 체결 이력 전체 북 (2022~2026 USD 10년 2억달러 6건 + JPY 10년 323억엔 3건) + 신규 JPY 30년 100억엔

USD: 2022-02 / 2022-06 / 2022-10 / 2023-06 / 2024-12 / 2026-06 체결, JPY: 2022-02 / 2023-06 / 2024-12 체결 (P1·P2·P4·P5 거래 + USD 2206).
보려는 것: 공사가 국면마다 발행해 쌓은 현실적인 북(원화 명목 약 2.6조, 신규의 약 30배)에 신규 장기물 1건의 증분.
  북이 커도 증분 효과가 커지는지, 아니면 시가 / 명목 비율과 잔존만기만으로 정해지는지.
시가 추정 (계산 전 손 계산): USD 6건 약 +1,035억 (2206 약 +31억: 환율 -76, 금리 +107), JPY 3건 약 +1,710억,
  합 약 +2,750억 (원화 명목의 약 +11%). 음의 시가는 USD 2202(약 -110억) 하나뿐. 잔존 5.2~9.5년, 명목 가중 평균 약 6.7년.
예상: 증분이 건별보다 크다, +30~+70%. P1과 ±15% 안에서 비슷하다.
이유: 신규 거래가 작으면 유효만기 상향 dM ~ 신규 명목 x (30 - M) / 북 명목이고 그것이 곱해지는 기존 EAD ~ 북 명목 x
  1.4 x (시가 / 명목 + 4%)라 북 크기는 약분된다. 남는 것은 시가 / 명목(P6 약 11% vs P1 13%)과 북 잔존(6.7 vs 7.8년)이라
  P6이 P1보다 조금 작을 것이다. 신규가 북보다 아주 작아 신규 쪽 유효만기 희석(30년 -> 약 7.5년)은 거의 완전하다.
"""
from lab.portfolio import common
from lab.portfolio.cases.p_high_fx import EXTRA as _P1
from lab.portfolio.cases.p_jpy_book import EXTRA as _P5
from lab.portfolio.cases.p_low_fx import EXTRA as _P2

BOOK = ["P_USD10_2202", "P_USD10_2206", "P_USD10_2210", "P_USD10_2306", "P_USD10_2412", "P_USD10_2606",
        "P_JPY10_2202", "P_JPY10_2306", "P_JPY10_2412"]
CASE = {"id": "P6", "title": "체결 이력 전체 북 (USD 6건 + JPY 3건, 2022~2026) + 신규 JPY 30년: 증분 vs 건별",
        "kind": "incremental", "book": BOOK, "new": "P_NEW_JPY30"}
EXTRA = {k: v for k, v in (_P1 | _P2 | _P5).items() if k in BOOK + [CASE["new"]]}
EXTRA["P_USD10_2206"] = ("기존 USD/KRW 10년 2억달러, 2022-06-15 체결 (원/달러 1,290, 체결일 par 쿠폰)",
                         lambda m: common.seasoned(m, "USD", 2e8, "2022-06-15", 10))
