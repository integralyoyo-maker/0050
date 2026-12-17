"""配息資料：ETF 的歷史除息日／金額、下一次除息（已公告或預估），輸出 docs/data/dividends.json（公開資料，不含任何個人持倉）。

資料來源（由可靠到不可靠）：
  1. Yahoo Finance（yfinance 的 Ticker.dividends）：「已經發生」的除息日與每單位金額。這是最可靠的部分。
  2. dividends_manual.json：你（或我）手動填入的「已公告但 Yahoo 還沒有」的除息日／金額／發放日。優先於 3。
  3. 證交所除權息預告表（TWT48U）：嘗試自動抓「已公告、尚未除息」的日期；沒測試過實際內容，抓不到或格式不符就略過，不會影響其他功能。
  4. 都沒有時，依歷史規律只「預估月份」（不給精確日期，也不會觸發倒數通知）。
發放日 Yahoo 沒有，只能從 dividends_manual.json 取得；沒有就顯示「—」。
"""
import json
import re
import sys
import urllib.request
import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANUAL = ROOT / "dividends_manual.json"

# 依媒體與歷史規律整理的「配息頻率」，只用來在沒有公告時預估月份；以投信公告為準。
FREQ = {
    "0050":   ("半年配", [1, 7]),
    "0056":   ("季配（1、4、7、10 月除息）", [1, 4, 7, 10]),
    "00878":  ("季配（2、5、8、11 月除息）", [2, 5, 8, 11]),
    "00919":  ("季配（3、6、9、12 月除息）", [3, 6, 9, 12]),
    "00981A": ("季配（3、6、9、12 月除息）", [3, 6, 9, 12]),
    "00406A": ("月配", list(range(1, 13))),
    "00407A": ("據報導不配息（待核實）", []),
    "00990A": ("配息頻率未確認", None),
}


def is_etf(code: str) -> bool:
    return code.startswith("00")


def code_of(symbol: str) -> str:
    return symbol.split(".")[0]


# ------------------------------------------------------------------ 資料來源
def fetch_history(symbol: str):
    """Yahoo 的現金股利歷史：回傳 [(date, amount)]，日期是除息日。失敗回傳 None（與「真的沒配息」的 [] 區分）。"""
    try:
        import yfinance as yf
        s = yf.Ticker(symbol).dividends
    except Exception as e:  # noqa: BLE001
        print(f"[配息] {symbol} 抓取失敗：{type(e).__name__}: {e}", file=sys.stderr)
        return None
    out = []
    for ts, v in s.items():
        d = ts.date() if hasattr(ts, "date") else ts
        if v and float(v) > 0:
            out.append((d, round(float(v), 4)))
    return sorted(out)


def _roc(s: str):
    m = re.search(r"(\d{2,3})\D+(\d{1,2})\D+(\d{1,2})", str(s))
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return dt.date(y + 1911 if y < 1911 else y, mo, d)
    except ValueError:
        return None


def fetch_twse_preview():
    """證交所『除權除息預告表』：{代號: {'ex': date, 'cash': float|None}}。格式沒實測過，任何不符就回傳空。"""
    url = "https://www.twse.com.tw/rwd/zh/exRight/TWT48U?response=json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        j = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
        fields, rows = j.get("fields") or [], j.get("data") or []
        fi = lambda *keys: next((i for i, f in enumerate(fields) if any(k in f for k in keys)), None)  # noqa: E731
        i_date, i_code, i_kind, i_val = fi("資料日期", "除權息日"), fi("股票代號", "代號"), fi("權/息"), fi("權值+息值", "息值")
        if None in (i_date, i_code):
            return {}
        out = {}
        for r in rows:
            d = _roc(r[i_date])
            if not d:
                continue
            cash = None
            try:
                if i_kind is not None and "息" in str(r[i_kind]) and "權" not in str(r[i_kind]) and i_val is not None:
                    cash = float(str(r[i_val]).replace(",", ""))
            except ValueError:
                cash = None
            out[str(r[i_code]).strip()] = {"ex": d, "cash": cash}
        print(f"[配息] 證交所預告表 {len(out)} 筆")
        return out
    except Exception as e:  # noqa: BLE001
        print(f"[配息] 證交所預告表略過：{type(e).__name__}: {e}", file=sys.stderr)
        return {}


def load_manual(path: Path = MANUAL):
    """{代號: [{'ex': date, 'cash': float|None, 'pay': date|None, 'note': str}]}"""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"::warning title=dividends_manual.json 格式錯誤::{e}")
        return {}
    out = {}
    for code, evs in raw.items():
        if code.startswith("_"):
            continue
        lst = []
        for e in evs:
            try:
                lst.append({"ex": dt.date.fromisoformat(e["ex"]), "cash": e.get("cash"),
                            "pay": dt.date.fromisoformat(e["pay"]) if e.get("pay") else None, "note": e.get("note", "")})
            except Exception:  # noqa: BLE001
                print(f"::warning title=dividends_manual.json::略過格式不符的項目 {code} {e}")
        out[code] = lst
    return out


# ------------------------------------------------------------------ 整理
def est_next_month(code: str, last_ex, today):
    """沒有公告時，依配息月份預估「下一次除息月份」（只到月份）。"""
    info = FREQ.get(code)
    if not info or not info[1]:
        return None
    months = info[1]
    floor = (last_ex.year, last_ex.month) if last_ex else (0, 0)
    for k in range(0, 14):
        yy, mm = today.year + (today.month - 1 + k) // 12, (today.month - 1 + k) % 12 + 1
        if mm in months and (yy, mm) > floor:
            return f"{yy}-{mm:02d}"
    return None


def iso(d):
    return d.isoformat() if d else None


def summarize(code: str, name: str, hist, manual_evs, twse, last_close, today):
    """單一標的的配息摘要。hist 可為 None（抓取失敗）。"""
    freq = FREQ.get(code, ("未知", None))[0]
    events = {}                                    # ex(date) -> dict
    for d, cash in (hist or []):
        events[d] = {"ex": d, "cash": cash, "pay": None, "src": "Yahoo"}
    for e in manual_evs or []:
        cur = events.get(e["ex"])
        if cur:                                    # Yahoo 已有：只補發放日，金額以 Yahoo 為準
            cur["pay"] = cur["pay"] or e["pay"]
            cur["note"] = e.get("note", "")
        else:
            events[e["ex"]] = {"ex": e["ex"], "cash": e["cash"], "pay": e["pay"], "src": "手動公告", "note": e.get("note", "")}
    tw = twse.get(code)
    if tw and tw["ex"] not in events and tw["ex"] >= today:
        events[tw["ex"]] = {"ex": tw["ex"], "cash": tw["cash"], "pay": None, "src": "證交所預告"}

    past = sorted((e for e in events.values() if e["ex"] <= today), key=lambda e: e["ex"])
    fut = sorted((e for e in events.values() if e["ex"] > today), key=lambda e: e["ex"])
    out = {"name": name, "freq": freq, "hist_ok": hist is not None}
    out["history"] = [{"ex": iso(e["ex"]), "cash": e["cash"], "pay": iso(e["pay"])} for e in past[-8:]][::-1]
    out["last"] = out["history"][0] if out["history"] else None
    if fut:
        e = fut[0]
        out["next"] = {"ex": iso(e["ex"]), "cash": e["cash"], "pay": iso(e["pay"]), "status": "announced",
                       "src": e["src"], "note": e.get("note", "")}
    else:
        est = est_next_month(code, past[-1]["ex"] if past else None, today)
        ref = past[-1]["cash"] if past else None
        out["next"] = {"ex": None, "est_month": est, "cash_ref": ref, "status": "estimated" if est else "none"}
    pays = sorted(e["pay"] for e in events.values() if e["pay"] and e["pay"] >= today)
    out["pay_next"] = iso(pays[0]) if pays else None
    ttm = round(sum(e["cash"] for e in past if e["cash"] and (today - e["ex"]).days <= 365), 4)
    out["ttm"] = ttm or None
    out["ttm_yield"] = round(ttm / last_close * 100, 2) if ttm and last_close else None
    return out


def build(entries, today=None, manual=None, twse=None):
    """entries: [(symbol, name, hist, last_close)] → dividends.json 內容。"""
    today = today or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    manual = load_manual() if manual is None else manual
    twse = fetch_twse_preview() if twse is None else twse
    items = {}
    for sym, name, hist, last_close in entries:
        code = code_of(sym)
        if not is_etf(code):
            continue
        items[code] = summarize(code, name, hist, manual.get(code), twse, last_close, today)
    return {"built": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"), "items": items}
