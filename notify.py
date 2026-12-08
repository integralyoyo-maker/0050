"""讀 docs/data 的最新日線訊號，透過 LINE Messaging API 推播給自己。

用法：
  python notify.py            # 有新訊號才推播（需要環境變數 LINE_CHANNEL_ACCESS_TOKEN、LINE_USER_ID）
  python notify.py --dry-run  # 只印出訊息，不送、不記錄
  python notify.py --test     # 送一則測試訊息，確認 LINE 設定正確

規則（全部取「最新一根日 K」當天出現的訊號；同一檔同一天同一訊號只通知一次）：
  買入提示：反彈試單、順勢重進、VSA 吸籌／強需求、任一策略出現買進點
  賣出提示：回檔調節、順勢放空、VSA 出貨、任一策略出現賣出點
每個資料日（最新收盤日）送一則「每日摘要」：新訊號＋清單內每檔概況＋備註；同一資料日若之後才出現新訊號，另送補充通知。
這些是技術訊號，不是投資建議。
"""
import argparse, json, os, sys, urllib.request, urllib.error, datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "docs" / "data"
STATE = ROOT / "notify_state.json"
SITE = os.environ.get("SITE_URL", "https://integralyoyo-maker.github.io/0050/")

BUY_E = {"bounce_probe": "反彈試單", "trend_reentry": "順勢重進"}
SELL_E = {"pullback_sell": "回檔調節", "trend_short": "順勢放空"}
BUY_V = {"absorb": "VSA吸籌", "strong_demand": "VSA強需求"}
SELL_V = {"distribute": "VSA出貨"}


def collect():
    idx = json.loads((DATA / "index.json").read_text(encoding="utf-8"))
    out = []
    for it in idx["items"]:
        try:
            d = json.loads((DATA / it["file"]).read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            print(f"略過 {it['symbol']}：{e}")
            continue
        if d.get("demo"):
            continue
        day = d["candles"][-1]["time"]
        buy, sell = [], []
        for s in d.get("esig", []):
            if s["time"] == day:
                if s["kind"] in BUY_E: buy.append(BUY_E[s["kind"]])
                if s["kind"] in SELL_E: sell.append(SELL_E[s["kind"]])
        for s in d.get("vsa", []):
            if s["time"] == day:
                if s["kind"] in BUY_V: buy.append(BUY_V[s["kind"]])
                if s["kind"] in SELL_V: sell.append(SELL_V[s["kind"]])
        for k, st in (d.get("strategies") or {}).items():
            for m in st["markers"]:
                if m["time"] == day:
                    (buy if m["side"] == "buy" else sell).append("策略：" + st["name"])
        now = d.get("now") or {}
        out.append(dict(symbol=it["symbol"], name=it["name"], day=day, close=it["close"], pct=it["pct"],
                        buy=buy, sell=sell, stale=bool(it.get("stale")),
                        regime=now.get("state"), pdi=now.get("pdi"), mdi=now.get("mdi"), adx=now.get("adx")))
    return out


WD = "一二三四五六日"


def md(d):
    return f"{d.month:02d}/{d.day:02d}（{WD[d.weekday()]}）"


def next_trading_day(day_str):
    """訊號日的下一個交易日（只排除週末；國定假日無法得知，備註裡已說明遇休市順延）。"""
    d = dt.date.fromisoformat(day_str) + dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


REGIME = {"t": "趨勢市", "x": "過渡區", "r": "盤整市"}

NOTES = """━━ 備註 ━━
1. 訊號日與可成交日：所有訊號都是用「收盤後」的日 K 算出，訊號日當天已經收盤、無法再成交，所以最快可成交日是下一個交易日（上面已直接換成日期；遇連假或休市日順延）。
2. 「可留意買入／賣出」是我取的名稱，不是保證。對有持股的人，「可留意賣出」比較貼切的意思是「趨勢轉空，可以考慮減碼或停損」，不是「現在賣最划算」；「可留意買入」是「出現止跌或需求跡象，可小量試單觀察」，不是保證會漲。
3. 訊號是落後的：是漲跌發生之後才確認，無法預測隔天走勢。大盤大跌（大漲）日常常很多檔同時出現同方向訊號，那是同一件事，不是多個獨立的訊號。
4. 各訊號定義（我自己訂的版本，不是任何網站的原始公式）：
• 順勢放空：EMA10＜EMA30＜EMA60（偏空排列）、ADX≥20（趨勢夠強）、−DI＞+DI（空方佔優），且收盤由上往下跌破 EMA10。
• 回檔調節：偏多排列（EMA10＞EMA30＞EMA60）時，收盤跌破 EMA10。
• 順勢重進：偏多排列、ADX≥20、+DI＞−DI，且收盤由下往上站回 EMA10。
• 反彈試單：偏空排列下，收盤低於 EMA30 超過 3 倍 ATR（跌深），且出現「前一日收黑、當日收紅」；同一波下跌至少相隔 5 個交易日才會再出現。
• VSA 吸籌：價格在布林下軌附近、爆量（大於 30 日均量 1.5 倍）下跌但收在當日區間上半。VSA 強需求：超大量（大於 2 倍）寬幅上漲、收在區間上緣。VSA 出貨：價格在布林上軌附近、爆量上漲但收在區間下半。
• 策略：布林通道均值回歸、多頭回檔（EMA200＋RSI）、VSA 吸籌／出貨，規則與歷史績效請看網站的「策略績效」。
5. 趨勢狀態：ADX≥25 為趨勢市，20～25 為過渡區，低於 20 為盤整市；+DI、−DI 比較多空哪方佔優。
6. ^TWII 加權指數是指數，不能直接買賣，只用來看大盤方向（可參考 0050）。
7. 這是技術訊號，不是投資建議，投資決定與風險請自行判斷；歷史回測不代表未來績效。
8. 通知時間可能因 GitHub 排程延遲，不一定在收盤後馬上送達；非交易日（資料沒有更新）不會送每日摘要。"""


def build_message(items, state, mark, now=None):
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    today = now.date()
    data_day = max((it["day"] for it in items), default=None)
    if data_day is None:
        return None
    skey = f"summary|{data_day}"
    need_summary = skey not in state
    lines = {"buy": [], "sell": []}
    for it in items:
        for side, verb in (("buy", "買入"), ("sell", "賣出")):
            new = []
            for label in it[side]:
                key = f"{it['symbol']}|{it['day']}|{side}|{label}"
                if need_summary or key not in state:   # 每日摘要列出資料日當天全部訊號（即使先前已通知過）
                    new.append(label)
                    if mark: state[key] = 1
            if new:
                sym = it["symbol"].split(".")[0]
                act = next_trading_day(it["day"])
                late = "（此日期已過，請以最新行情為準）" if act < today else ""
                warn = "（舊資料）" if it["stale"] else ""
                idx = "（指數，僅供看大盤方向）" if it["symbol"].startswith("^") else ""
                lines[side].append(f"• {sym} {it['name']}{idx}　收 {it['close']:.2f}（{it['pct']:+.2f}%）{warn}\n   {'、'.join(new)}　→ 可於 {md(act)}起{verb}{late}")
    if not (lines["buy"] or lines["sell"]) and not need_summary:
        return None
    dd = dt.date.fromisoformat(data_day)
    head = f"📊 台股每日摘要｜收盤資料日 {md(dd)}" if need_summary else f"📊 台股訊號補充通知｜資料日 {md(dd)}"
    parts = [head + f"\n通知時間 {now.strftime('%m/%d %H:%M')}（台北）"]
    if lines["buy"]:
        parts.append("🔴 可留意買入（訊號為收盤後確認，日期是最快可成交日）\n" + "\n".join(lines["buy"]))
    if lines["sell"]:
        parts.append("🟢 可留意賣出（訊號為收盤後確認，日期是最快可成交日）\n" + "\n".join(lines["sell"]))
    if not (lines["buy"] or lines["sell"]):
        parts.append("今天清單內沒有新的買入或賣出訊號。")
    if need_summary:
        ov = []
        for it in items:
            rg = REGIME.get(it["regime"], "—")
            bias = "" if it["pdi"] is None else ("・多方佔優" if it["pdi"] > it["mdi"] else "・空方佔優")
            sym = it["symbol"].split(".")[0]
            old = f"（舊資料 {it['day']}）" if it["day"] != data_day else ""
            ov.append(f"• {sym} {it['name']}　{it['close']:.2f}（{it['pct']:+.2f}%）\n   {rg}{bias}{old}")
        parts.append("━━ 清單概況（收盤價・漲跌・趨勢狀態）━━\n" + "\n".join(ov))
        if mark: state[skey] = 1
    parts.append(NOTES)
    parts.append(SITE)
    return "\n\n".join(parts)


def push(text):
    token, uid = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN"), os.environ.get("LINE_USER_ID")
    if not token or not uid:
        print("::warning::未設定 LINE_CHANNEL_ACCESS_TOKEN / LINE_USER_ID，沒有送出 LINE 通知")
        return False
    chunks, cur = [], ""
    for para in text.split("\n\n"):
        if cur and len(cur) + len(para) + 2 > 4500:
            chunks.append(cur); cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    chunks.append(cur)
    for c in chunks:
        body = json.dumps({"to": uid, "messages": [{"type": "text", "text": c}]}).encode()
        req = urllib.request.Request("https://api.line.me/v2/bot/message/push", data=body,
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            urllib.request.urlopen(req, timeout=20).read()
        except urllib.error.HTTPError as e:
            print(f"::error::LINE 回應 {e.code}：{e.read().decode(errors='replace')[:300]}")
            return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    if a.test:
        sys.exit(0 if push("✅ 台股訊號網站的 LINE 通知設定成功。\n" + SITE) else 1)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    msg = build_message(collect(), state, mark=not a.dry_run)
    if not msg:
        print("今天沒有新的買賣訊號，不通知。"); return
    print(msg)
    if a.dry_run: return
    if push(msg):
        # 只保留最近 400 筆，避免檔案無限變大
        keys = list(state)[-400:]
        STATE.write_text(json.dumps({k: 1 for k in keys}, ensure_ascii=False, indent=0), encoding="utf-8")
        print("已送出。")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
