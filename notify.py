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

持倉角色分流（設定見 holdings.py；均價放在 GitHub Secret HOLDINGS_JSON）：
  exit（待汰換）：真實損益率（扣賣出手續費＋證交稅）< 0 完全靜音；0～+2.99% 提示回本可先賣一半；≥ +3% 提示全數清倉轉入 0050。
  core（核心存股）：不發任何賣出／放空；只有現價低於均價，且（折價 ≥ 8% 或 觸及布林下軌 或 VSA 吸籌／強需求）才發「低接」提示。
另外會送「除息提醒」：除息日前 7 天、除息日隔天各一次（見 dividends.py）。
"""
import argparse, json, os, sys, urllib.request, urllib.error, datetime as dt
from pathlib import Path

import holdings as H

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("NOTIFY_DATA") or ROOT / "docs" / "data")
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
        bbd = {p["time"]: p["value"] for p in (d.get("lines") or {}).get("bb_dn", [])}
        last = d["candles"][-1]
        bb_touch = bbd.get(day) is not None and last["low"] is not None and last["low"] <= bbd[day]
        vsa_buy = [BUY_V[x["kind"]] for x in d.get("vsa", []) if x["time"] == day and x["kind"] in BUY_V]
        out.append(dict(symbol=it["symbol"], name=it["name"], day=day, close=it["close"], pct=it["pct"],
                        closes=[(c["time"], c["close"]) for c in d["candles"][-12:]], bb_touch=bool(bb_touch), vsa_buy=vsa_buy,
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


def act_info(it, side):
    act = next_trading_day(it["day"])
    return act


def signal_rows(items, today):
    """資料日當天全部訊號（不管是否通知過），給網頁摘要與每日 LINE 使用。"""
    rows = {"buy": [], "sell": []}
    for it in items:
        for side in ("buy", "sell"):
            if it[side]:
                act = next_trading_day(it["day"])
                rows[side].append(dict(symbol=it["symbol"].split(".")[0], name=it["name"], close=it["close"], pct=it["pct"],
                                       labels=list(dict.fromkeys(it[side])), act=md(act), past=act < today,
                                       stale=it["stale"], index=it["symbol"].startswith("^"), signal_day=it["day"]))
    return rows


def make_summary(items, now):
    today = now.date()
    data_day = max((it["day"] for it in items), default=None)
    if data_day is None:
        return None
    rows = signal_rows(items, today)
    ov = []
    for it in items:
        ov.append(dict(symbol=it["symbol"].split(".")[0], name=it["name"], close=it["close"], pct=it["pct"],
                       regime=REGIME.get(it["regime"], "—"),
                       bias="" if it["pdi"] is None else ("多方佔優" if it["pdi"] > it["mdi"] else "空方佔優"),
                       day=it["day"], old=it["day"] != data_day))
    return dict(data_day=data_day, data_day_text=md(dt.date.fromisoformat(data_day)), generated=now.strftime("%Y-%m-%d %H:%M"),
                buy=rows["buy"], sell=rows["sell"], overview=ov, notes=NOTES.split("\n"))


def build_message(items, state, mark, now=None):
    """LINE 訊息：只放新訊號（精簡）；清單概況與備註放在網頁。"""
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    today = now.date()
    data_day = max((it["day"] for it in items), default=None)
    if data_day is None:
        return None
    skey = f"summary|{data_day}"
    need_summary = skey not in state
    rows = signal_rows(items, today)
    # 補充通知（同一資料日已送過摘要）只列「還沒通知過」的訊號
    def fresh(it, side):
        out = []
        for label in it[side]:
            key = f"{it['symbol']}|{it['day']}|{side}|{label}"
            if need_summary or key not in state:
                out.append(label)
                if mark: state[key] = 1
        return out
    blocks = {"buy": [], "sell": []}
    for it in items:
        for side, verb in (("buy", "買入"), ("sell", "賣出")):
            new = fresh(it, side)
            if not new:
                continue
            act = next_trading_day(it["day"])
            tag = "（指數，僅看大盤）" if it["symbol"].startswith("^") else ""
            tag += "（舊資料）" if it["stale"] else ""
            tag += "（已過）" if act < today else ""
            blocks[side].append(f"• {it['symbol'].split('.')[0]} {it['name']}{tag}\n"
                                f"  收 {it['close']:.2f}（{it['pct']:+.2f}%）\n"
                                f"  {'、'.join(new)} → {md(act)}起可{verb}")
    role_blocks = {"exit": [], "core": []}
    for it in items:
        b = alert_block(it, state, mark)
        if b:
            role_blocks[it["alert"]["kind"]].append(b)
    has_role = bool(role_blocks["exit"] or role_blocks["core"])
    if not (blocks["buy"] or blocks["sell"] or has_role) and not need_summary:
        return None
    dd = dt.date.fromisoformat(data_day)
    head = f"📊 台股每日摘要｜{md(dd)}收盤" if need_summary else f"📊 台股訊號補充通知｜{md(dd)}收盤"
    parts = [head]
    if blocks["buy"]:
        parts.append("🔴 可留意買入\n\n" + "\n\n".join(blocks["buy"]))
    if blocks["sell"]:
        parts.append("🟢 可留意賣出\n\n" + "\n\n".join(blocks["sell"]))
    if role_blocks["exit"]:
        parts.append("🚪 待汰換部位（損益率已扣賣出手續費＋證交稅）\n\n" + "\n\n".join(role_blocks["exit"]))
    if role_blocks["core"]:
        parts.append("🛒 核心存股低接\n\n" + "\n\n".join(role_blocks["core"]))
    if not (blocks["buy"] or blocks["sell"] or has_role):
        parts.append("今天清單內沒有新的買入或賣出訊號。")
    if need_summary and mark:
        state[skey] = 1
    parts.append("📋 清單概況、訊號定義與備註請看網頁：\n" + SITE + "\n（技術訊號，非投資建議）")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- 持倉角色分流
def code_of(sym):
    return sym.split(".")[0].upper()


def isoweek(day_str):
    y, w, _ = dt.date.fromisoformat(day_str).isocalendar()
    return f"{y}W{w:02d}"


def apply_roles(items, cfg):
    """依持倉角色改寫每檔的買賣提示；回傳新的 items（原本的不動，網頁摘要仍用原本的）。
    只有「有設定角色」的標的受影響；沒設定均價的標的維持原本行為（但 core 仍不發賣出）。"""
    out = []
    for it in items:
        it = {**it, "buy": list(it["buy"]), "sell": list(it["sell"]), "alert": None}
        h = cfg["holdings"].get(code_of(it["symbol"]))
        if h:
            avg, price, code = h["avg_cost"], it["close"], code_of(it["symbol"])
            pnl = H.net_pnl(cfg, code, price, avg, h.get("fee_discount")) if avg else None
            if h["role"] == "exit":
                if not cfg["exit_buy_alerts"]:
                    it["buy"] = []
                if pnl is not None:
                    tech = it["sell"]
                    it["sell"] = []                       # 技術性賣出提示一律由損益率規則取代
                    if pnl >= 0.03:
                        it["alert"] = dict(kind="exit", tier="gain3", pnl=pnl, avg=avg, tech=tech)
                    elif pnl >= 0:
                        it["alert"] = dict(kind="exit", tier="breakeven", pnl=pnl, avg=avg, tech=tech)
                    # pnl < 0：完全靜音（sell 已清空）
            else:   # core
                it["sell"] = []
                if avg:
                    it["buy"] = []
                    if price < avg:
                        disc = (avg - price) / avg * 100
                        why = []
                        if disc >= cfg["core_discount_pct"]:
                            why.append(f"低於均價 {cfg['core_discount_pct']:g}% 以上")
                        if it.get("bb_touch"):
                            why.append("觸及布林下軌")
                        if it.get("vsa_buy"):
                            why.extend(it["vsa_buy"])
                        if why:
                            it["alert"] = dict(kind="core", disc=disc, avg=avg, why=why, event=bool(it.get("bb_touch") or it.get("vsa_buy")))
        out.append(it)
    return out


def alert_block(it, state, mark):
    """回傳這檔的角色提示文字（已通知過就回傳 None）。exit：同一損益等級每週最多提醒一次；core：有技術事件每天一次，只有折價則每週一次。"""
    a = it["alert"]
    if not a:
        return None
    code = code_of(it["symbol"])
    if a["kind"] == "exit":
        key = f"pnl|{code}|{a['tier']}|{isoweek(it['day'])}"
    else:
        key = f"core|{code}|{it['day'] if a['event'] else isoweek(it['day'])}"
    if key in state:
        return None
    if mark:
        state[key] = 1
    act = next_trading_day(it["day"])
    head = f"• {code} {it['name']}\n  收 {it['close']:.2f}（{it['pct']:+.2f}%）｜均價 {a['avg']:.2f}"
    if a["kind"] == "exit":
        if a["tier"] == "gain3":
            line = f"💰 達標獲利 +3%（損益率 {a['pnl'] * 100:+.2f}%），建議全數清倉轉入 0050"
        else:
            line = f"🔔 已回本解套（損益率 {a['pnl'] * 100:+.2f}%），可留意先賣出一半保本"
        tech = f"\n  （技術面同時出現：{'、'.join(dict.fromkeys(a['tech']))}）" if a["tech"] else ""
        return f"{head}\n  {line}{tech}\n  最快 {md(act)}起可成交"
    line = f"🛒 低於均價甜甜區（目前較均價折價 {a['disc']:.2f}%），符合分批低接條件"
    return f"{head}\n  {line}\n  符合：{'、'.join(a['why'])}\n  最快 {md(act)}起可買入"


# ---------------------------------------------------------------- 除息提醒
def next_weekday(d):
    d += dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def prev_weekday(d):
    d -= dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def load_dividends():
    f = DATA / "dividends.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("items", {}) if f.exists() else {}
    except Exception as e:  # noqa: BLE001
        print(f"略過配息資料：{e}")
        return {}


def holding_line(it, cfg, price):
    """持倉對照（只在 LINE 私訊裡顯示）。"""
    h = cfg["holdings"].get(code_of(it["symbol"])) if it else None
    if not h or not h["avg_cost"]:
        return ""
    code, avg = code_of(it["symbol"]), h["avg_cost"]
    pnl = H.net_pnl(cfg, code, price, avg, h.get("fee_discount")) * 100
    diff = (price / avg - 1) * 100
    s = f"\n  你的均價 {avg:.2f}｜現價較均價 {diff:+.2f}%｜預估真實損益 {pnl:+.2f}%"
    if h["role"] == "core":
        s += f"\n  核心存股：低接門檻是低於均價 {cfg['core_discount_pct']:g}% 以上（" + ("已達）" if diff <= -cfg["core_discount_pct"] else "未達）")
    else:
        s += "\n  待汰換部位：以損益率規則為主（≥0% 可先賣一半、≥+3% 清倉轉 0050）"
    return s


def dividend_messages(today, state, mark, divs, items, cfg):
    """除息日前 7 天內（第一次看到時）與除息日隔天（含之後 3 天內補送），各通知一次。回傳訊息文字清單。"""
    by = {code_of(i["symbol"]): i for i in items}
    pre, post = [], []
    for code, d in divs.items():
        it = by.get(code)
        evs = []
        nx = d.get("next") or {}
        if nx.get("ex"):
            evs.append(("next", nx))
        for ev in d.get("history", [])[:3]:
            evs.append(("hist", ev))
        seen = set()
        for kind, ev in evs:
            ex = dt.date.fromisoformat(ev["ex"])
            if ev["ex"] in seen:
                continue
            seen.add(ev["ex"])
            days = (ex - today).days
            cash = ev.get("cash")
            cash_s = f"{cash:g} 元／單位" if cash else "金額待公告"
            pay = ev.get("pay") or (nx.get("pay") if kind == "next" else None)
            k7 = f"div7|{code}|{ev['ex']}"
            if 1 <= days <= 7 and k7 not in state:
                ref = it["close"] if it else None
                yl = f"（單次約 {cash / ref * 100:.2f}%）" if cash and ref else ""
                pre.append(f"• {code} {d['name']}\n  {days} 天後除息：{md(ex)}　最後買進日約 {md(prev_weekday(ex))}\n"
                           f"  配息 {cash_s}{yl}" + (f"\n  發放日 {md(dt.date.fromisoformat(pay))}" if pay else "") +
                           (f"\n  註：{nx['note']}" if kind == "next" and nx.get("note") else ""))
                if mark: state[k7] = 1
            k1 = f"div1|{code}|{ev['ex']}"
            nd = next_weekday(ex)
            if kind == "hist" and nd <= today <= nd + dt.timedelta(days=3) and k1 not in state and it:
                cl = dict(it.get("closes") or [])
                dates = sorted(cl)
                if ev["ex"] not in cl or not cash:
                    continue                                   # 資料還沒更新到除息日，或金額未知：下次再送
                pre_c = cl[dates[dates.index(ev["ex"]) - 1]] if dates.index(ev["ex"]) > 0 else None
                if not pre_c:
                    continue
                ref = pre_c - cash
                latest = it["close"]
                fill = (latest - ref) / cash * 100
                post.append(f"• {code} {d['name']}\n  {md(ex)}除息 {cash:g} 元／單位（約 {cash / pre_c * 100:.2f}%）\n"
                            f"  除息前收盤 {pre_c:.2f} → 除息參考價 {ref:.2f}\n"
                            f"  最新收盤 {latest:.2f}（{it['day'][5:].replace('-', '/')}），填息進度 {fill:.0f}%" +
                            (f"（還差 {pre_c - latest:.2f} 元）" if fill < 100 else "（已填息）") +
                            holding_line(it, cfg, latest))
                if mark: state[k1] = 1
    msgs = []
    if pre:
        msgs.append("💸 除息提醒（7 天內）\n\n" + "\n\n".join(pre) + "\n\n最後買進日＝除息日前一個交易日（遇休市以公告為準）；除息日當天買進不能領這一次股息。\n（資料整理，非投資建議）")
    if post:
        msgs.append("💸 除息隔日回顧（想買入可參考）\n\n" + "\n\n".join(post) + "\n\n除息後股價會扣掉股息，不代表便宜；是否買入請自行評估。\n（資料整理，非投資建議）")
    return msgs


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
    items = collect()
    if not a.dry_run:      # 網頁頂端的「每日摘要」；每次執行都更新
        sm = make_summary(items, dt.datetime.now(dt.timezone(dt.timedelta(hours=8))))
        if sm:
            (DATA / "summary.json").write_text(json.dumps(sm, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    cfg, src = H.load()                  # 持股設定（含均價）只在這裡使用；網頁摘要用的是套用角色前的 items
    n_cost = sum(1 for h in cfg["holdings"].values() if h["avg_cost"])
    print(f"持股設定：{src}，{len(cfg['holdings'])} 檔有角色、{n_cost} 檔有均價")
    role_items = apply_roles(items, cfg)
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    msgs = []
    msg = build_message(role_items, state, mark=not a.dry_run)
    if msg:
        msgs.append(msg)
    today = dt.date.fromisoformat(os.environ["NOTIFY_TODAY"]) if os.environ.get("NOTIFY_TODAY") else now.date()   # NOTIFY_TODAY 僅供測試
    msgs += dividend_messages(today, state, not a.dry_run, load_dividends(), role_items, cfg)
    if not msgs:
        print("今天沒有新的買賣訊號或除息提醒，不通知。"); return
    for m in msgs:
        print(m + "\n" + "-" * 30)
    if a.dry_run: return
    ok = True
    for m in msgs:
        ok = push(m) and ok
    if ok:
        # 只保留最近 400 筆，避免檔案無限變大
        keys = list(state)[-400:]
        STATE.write_text(json.dumps({k: 1 for k in keys}, ensure_ascii=False, indent=0), encoding="utf-8")
        print("已送出。")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
