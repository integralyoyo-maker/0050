"""個人持倉設定（只含角色分類與成交均價，不含股數／市值）與「預估真實損益率」計算。

設定來源（優先順序）：
  1. 環境變數 HOLDINGS_JSON（GitHub Secret）—— 建議用這個，倉庫是公開的，均價不會外洩。
  2. holdings.json（本機測試用；已列入 .gitignore，請不要提交）。
  3. holdings.example.json（範例，沒有均價；只提供角色分類）。

格式：
{
  "fee_discount": 0.6,          // 券商手續費折數（0.6 折 = 牌告 0.1425% × 0.6）
  "min_fee": 1,                 // 最低手續費（元）。沒有股數資料，這個值只在說明裡出現，不參與每股損益計算
  "count_buy_fee": false,       // true＝成本也加計買進手續費
  "exit_buy_alerts": false,     // exit 部位是否還要收到買入訊號（預設不要）
  "core_discount_pct": 8,       // core：低於均價幾 % 以上就算「折價門檻」
  "holdings": { "0050": {"role": "core", "avg_cost": 94.54}, "00406A": {"role": "exit", "avg_cost": 9.32}, ... }
}
"""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BASE_FEE = 0.001425
TAX_ETF, TAX_STOCK = 0.001, 0.003


def tax_rate(code: str) -> float:
    """ETF（代號 00 開頭）賣出證交稅 0.1%，一般股票 0.3%。"""
    return TAX_ETF if code.startswith("00") else TAX_STOCK


def load(env=None, root: Path = ROOT):
    """回傳 (設定 dict, 來源說明)。設定錯誤時回傳空設定並印出警告，不讓通知整個失敗。"""
    env = os.environ if env is None else env
    raw, src = (env.get("HOLDINGS_JSON") or "").strip(), "Secret HOLDINGS_JSON"
    if not raw:
        for name in ("holdings.json", "holdings.example.json"):
            f = root / name
            if f.exists():
                raw, src = f.read_text(encoding="utf-8"), name
                break
    try:
        cfg = json.loads(raw) if raw else {}
    except Exception as e:  # noqa: BLE001
        print(f"::warning title=持股設定格式錯誤::{src} 不是合法 JSON（{e}），本次不套用持股規則")
        return normalize({}), "（無）"
    return normalize(cfg), src


def normalize(cfg: dict) -> dict:
    out = {
        "fee_discount": float(cfg.get("fee_discount", 0.6)),
        "min_fee": float(cfg.get("min_fee", 1)),
        "count_buy_fee": bool(cfg.get("count_buy_fee", False)),
        "exit_buy_alerts": bool(cfg.get("exit_buy_alerts", False)),
        "core_discount_pct": float(cfg.get("core_discount_pct", 8)),
        "holdings": {},
    }
    for code, h in (cfg.get("holdings") or {}).items():
        role = h.get("role")
        if role not in ("core", "exit"):
            continue
        avg = h.get("avg_cost")
        try:
            avg = float(avg) if avg not in (None, "") else None
        except (TypeError, ValueError):
            avg = None
        out["holdings"][str(code).upper()] = {"role": role, "avg_cost": avg if avg and avg > 0 else None,
                                              "fee_discount": float(h["fee_discount"]) if h.get("fee_discount") else None}
    return out


def net_pnl(cfg: dict, code: str, price: float, avg: float, discount=None):
    """預估真實損益率（小數，0.03＝+3%）：賣出價扣手續費與證交稅，相對於成交均價。
    手續費＝牌告 0.1425% × 折數；沒有股數所以不處理「最低手續費」（對一般張數影響很小，零股才明顯）。"""
    d = discount if discount else cfg["fee_discount"]
    fee = BASE_FEE * d
    buy_cost = avg * (1 + fee) if cfg["count_buy_fee"] else avg
    return price * (1 - fee - tax_rate(code)) / buy_cost - 1
