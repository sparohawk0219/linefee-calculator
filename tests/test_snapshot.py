"""스냅샷 필수 키·테너 검사 단정 (블룸버그 없이, 합성 스냅샷). python -m tests.test_snapshot"""
import copy
import json
import os
import sys

from linefee.market import TICKERS, check_snapshot

FAILS = []


def check(label, ok):
    print(f"  {'ok  ' if ok else '실패'} {label}")
    if not ok:
        FAILS.append(label)


def full():
    snap = {k: {str(n): 1.0 for n in g} for k, g in TICKERS.items()} | {"missing": []}
    snap["hist"] = {"labels": [], "sigma": {}, "corr": []}
    return snap


def raises(snap, *words):
    try:
        check_snapshot(snap)
    except ValueError as e:
        return all(w in str(e) for w in words)
    return False


if __name__ == "__main__":
    print("스냅샷 필수 키·테너 (L-015)")
    check("완전한 스냅샷 통과", raises(full()) is False)
    s = full(); del s["usd_ois"]["10Y"]
    check("usd_ois 10Y 누락 -> 오류에 usd_ois.10Y", raises(s, "usd_ois.10Y"))
    s = full(); del s["vol_USDJPY"]
    check("vol_USDJPY 통째 누락 -> 오류", raises(s, "vol_USDJPY.1"))
    s = full(); del s["spot"]["USDJPY"]
    check("spot.USDJPY 누락 -> 오류", raises(s, "spot.USDJPY"))
    s = full(); s["fx_pts_USD"] = {}; s["fx_pts_JPY"] = {}
    check("스왑포인트는 선택 (없어도 통과)", raises(s) is False)
    print("스냅샷 값 검사 (L-026), 선택 그룹 누락 시 load (L-027)")
    s = full(); s["usd_ois"] = {k: 0.0437 for k in s["usd_ois"]}
    check("금리가 소수 단위 -> 오류", raises(s, "usd_ois", "소수"))
    s = full(); s["spot"]["USDJPY"] = -8.4
    check("환율 음수 -> 오류", raises(s, "spot.USDJPY"))
    s = full(); s["usd_ois"]["5Y"] = float("nan")
    check("NaN -> 오류", raises(s, "usd_ois.5Y"))
    s = full(); s["usd_ois"]["5Y"] = None
    check("None -> 오류", raises(s, "usd_ois.5Y"))
    s = full(); s["usd_ois"]["5Y"] = "4.37"
    check("문자열 -> 오류", raises(s, "usd_ois.5Y"))
    s = full(); del s["hist"]
    check("hist 누락 -> 오류", raises(s, "hist"))
    s = full(); s["vol_USD"]["3"] = 0
    check("변동성 0 -> 오류", raises(s, "vol_USD.3"))
    s = full(); del s["spot"]["JPY"]
    check("spot.JPY(JPYKRW) 누락은 정상 (교차 환율로 대신, M20)", raises(s) is False)
    s = full(); s["fx_pts_USD"]["1W"] = -0.1
    check("스왑포인트 음수는 정상", raises(s) is False)
    try:
        import json, tempfile
        from pathlib import Path

        from linefee.market import SNAPSHOT, load
        if SNAPSHOT.exists():
            snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
            for k in ("fx_pts_USD", "fx_pts_JPY"):
                snap.pop(k, None)
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "s.json"
                p.write_text(json.dumps(snap), encoding="utf-8")
                m = load(p)
            check("스왑포인트 키가 파일에 없어도 load -> short_end=False", m.short_end is False)
            snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
            m = load(SNAPSHOT)
            check("JPYKRW 현물은 스냅샷 호가 그대로 (M20, L-023)",
                  m.spot_quote["JPY"] == snap["spot"]["JPY"] and not m.notes)
            del snap["spot"]["JPY"]
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "s.json"
                p.write_text(json.dumps(snap), encoding="utf-8")
                m = load(p)
            check("JPYKRW 호가가 없으면 교차 환율로 대신하고 안내",
                  abs(m.spot_quote["JPY"] - snap["spot"]["USD"] / snap["spot"]["USDJPY"]) < 1e-12
                  and any("JPYKRW" in n for n in m.notes))
    except Exception as e:
        check(f"스왑포인트 키 없는 스냅샷 load ({type(e).__name__}: {e})", False)
    print("깨진 스왑션 파일 (L-106)")
    try:
        import tempfile
        from pathlib import Path

        from linefee import market as mk
        with tempfile.TemporaryDirectory() as d:
            old_env = os.environ.get("LINEFEE_DATA_DIR")
            os.environ["LINEFEE_DATA_DIR"] = d          # 로컬 KRW CSV 없는 빈 데이터 폴더
            try:
                real = mk.SWPT_SNAPSHOT.read_text(encoding="utf-8") if mk.SWPT_SNAPSHOT.exists() else "{}"
                for label, text in (("2,000바이트로 자른 JSON", real[:2000]),
                                    ("USD가 리스트인 JSON", json.dumps({"as_of": "2026-01-01", "USD": [1, 2, 3]})),
                                    ("최상위가 리스트인 JSON", "[1, 2]")):
                    p = Path(d) / "swaption_snapshot.json"
                    p.write_text(text, encoding="utf-8")
                    notes = []
                    try:
                        out = mk.load_swaptions(p, notes=notes)
                    except Exception as e:
                        out, notes = None, [f"예외 {type(e).__name__}"]
                    check(f"{label}: 예외 없이 USD 없음 + 사유", out is not None and "USD" not in out
                          and any("swaption_snapshot.json" in n for n in notes))
                bad_csv = Path(d) / "swaption_vol_KRW.csv"
                bad_csv.write_bytes(b"\xff\xfe\x00bad")
                notes = []
                try:
                    out = mk.load_swaptions(Path(d) / "없음.json", notes=notes)
                except Exception as e:
                    out = None
                check("깨진 KRW CSV: 예외 없이 KRW 없음 + 사유", out is not None and "KRW" not in out
                      and any("swaption_vol_KRW.csv" in n for n in notes))
                check("swaption_files: 스냅샷 JSON과 데이터 폴더 KRW CSV", mk.swaption_files()[1] == bad_csv)
            finally:
                if old_env is None:
                    os.environ.pop("LINEFEE_DATA_DIR", None)
                else:
                    os.environ["LINEFEE_DATA_DIR"] = old_env
    except Exception as e:
        check(f"깨진 스왑션 파일 시험 ({type(e).__name__}: {e})", False)
    sys.exit(1 if FAILS else 0)
