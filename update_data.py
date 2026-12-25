import os
import json
import calendar
import requests
from datetime import datetime, timedelta, date
import pandas as pd
from FinMind.data import DataLoader

# ==========================================
# 自訂防守認錯線 (以後想調整點位直接改這裡)
DEFENSE_LINE = 38244
# ==========================================

def send_telegram(message: str):
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        print("未設定 Telegram 金鑰，跳過推播。")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML"
    }
    resp = requests.post(url, json=payload, timeout=10)
    print("Telegram 推播狀態:", resp.status_code, resp.text)

def load_calendar_config(path: str = "calendar_config.json") -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print("讀取 calendar_config.json 失敗:", e)
        return {}

def estimate_third_wednesday(year: int, month: int) -> date:
    cal = calendar.monthcalendar(year, month)
    wednesdays = [week[calendar.WEDNESDAY] for week in cal if week[calendar.WEDNESDAY] != 0]
    return date(year, month, wednesdays[2])

def compute_settlement_info(ref_date_str: str, cfg: dict):
    ref_date = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    holidays = set(cfg.get("market_holidays", []))
    raw_dates = sorted(set(cfg.get("tx_monthly_settlement_dates", [])))
    settlement_dates = [datetime.strptime(d, "%Y-%m-%d").date() for d in raw_dates]

    cfg_year = cfg.get("calendar_year")
    is_fallback = False
    status = "verified"
    warning = None

    if not cfg:
        is_fallback = True
        status = "missing"
        warning = "缺少 calendar_config.json，改以週三推算"
    elif cfg_year is not None and ref_date.year > int(cfg_year):
        is_fallback = True
        status = "unverified_fallback"
        warning = f"行事曆僅維護至 {cfg_year} 年，改以週三推算"

    future_dates = [d for d in settlement_dates if d >= ref_date]
    if future_dates:
        next_settlement = future_dates[0]
    else:
        is_fallback = True
        if status == "verified":
            status = "unverified_fallback"
            warning = "找不到後續結算日，改以週三推算"
        y, m = ref_date.year, ref_date.month
        est = estimate_third_wednesday(y, m)
        if est < ref_date:
            m += 1
            if m > 12:
                m = 1
                y += 1
            est = estimate_third_wednesday(y, m)
        next_settlement = est

    # 計算剩餘交易日（排除六日與 market_holidays）
    trading_days = 0
    cursor = ref_date
    while cursor < next_settlement:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5 and cursor.strftime("%Y-%m-%d") not in holidays:
            trading_days += 1

    if trading_days >= 6:
        level, label = "L0", "常態期"
    elif trading_days >= 3:
        level, label = "L1", "暖身窗"
    elif trading_days >= 1:
        level, label = "L2", "結算警戒窗"
    else:
        level, label = "L3", "結算日"

    alert_days = int(cfg.get("telegram_settlement_alert_days", 5))
    contract_ym = f"{next_settlement.year}{next_settlement.month:02d}"

    calendar_status = {
        "source": "calendar_config.json" if cfg else "fallback",
        "calendar_year": cfg_year,
        "status": status,
        "is_fallback": is_fallback,
        "last_verified": cfg.get("last_verified"),
        "warning": warning
    }

    settlement_countdown = {
        "contract": f"TX_{contract_ym}",
        "settlement_date": next_settlement.strftime("%Y-%m-%d"),
        "remaining_trading_days": trading_days,
        "remaining_calendar_days": (next_settlement - ref_date).days,
        "window_level": level,
        "window_label": label,
        "show_in_telegram": trading_days <= alert_days
    }
    return calendar_status, settlement_countdown

def compute_dual_investor_alignment(df: pd.DataFrame, threshold: int, trading_days_to_settlement: int):
    if len(df) < 2:
        return {
            "status": "normal",
            "label": "資料不足",
            "foreign_delta": 0,
            "trust_delta": 0,
            "streak_days": 0,
            "rollover_note": False
        }

    f_diff = df["foreign_tx_oi"].diff()
    t_diff = df["trust_tx_oi"].diff()

    latest_f = int(f_diff.iloc[-1])
    latest_t = int(t_diff.iloc[-1])

    def dir_of(val):
        if val >= threshold:
            return "long"
        if val <= -threshold:
            return "short"
        return "flat"

    latest_dir = dir_of(latest_f)
    streak = 0
    if latest_dir in ("long", "short") and dir_of(latest_t) == latest_dir:
        for i in range(len(df) - 1, 0, -1):
            fd = dir_of(f_diff.iloc[i])
            td = dir_of(t_diff.iloc[i])
            if fd == latest_dir and td == latest_dir:
                streak += 1
            else:
                break

    rollover_note = trading_days_to_settlement <= 1

    if streak >= 2:
        status = "共振偏多" if latest_dir == "long" else "共振偏空"
        label = f"🚨 連續 {streak} 日{status}"
    elif streak == 1:
        status = "同向偏多" if latest_dir == "long" else "同向偏空"
        label = f"⚡ 單日{status}（觀察）"
    else:
        status = "對作／中性"
        label = "一般對作／中性"

    return {
        "status": status,
        "label": label,
        "foreign_delta": latest_f,
        "trust_delta": latest_t,
        "streak_days": streak,
        "rollover_note": rollover_note
    }

def main():
    cfg = load_calendar_config()
    threshold = int(cfg.get("alignment_threshold", 1500))

    api = DataLoader()
    end_date = datetime.now().strftime("%Y-%m-%d")
    start_date = (datetime.now() - timedelta(days=365 * 3)).strftime("%Y-%m-%d")

    # 1. 抓取大盤加權指數 (TAIEX)
    taiex_df = api.taiwan_stock_daily(stock_id="TAIEX", start_date=start_date, end_date=end_date)
    taiex = taiex_df[["date", "close"]].rename(columns={"close": "taiex_close"})

    # 2. 抓取三大法人現貨買賣超 (外資)
    inst_df = api.taiwan_stock_institutional_investors_total(start_date=start_date, end_date=end_date)
    foreign_spot = inst_df[inst_df["name"] == "Foreign_Investor"].copy()
    foreign_spot["foreign_spot_billion"] = (foreign_spot["buy"] - foreign_spot["sell"]) / 1e8
    foreign_spot = foreign_spot[["date", "foreign_spot_billion"]]

    # 3. 抓取台指期三大法人未平倉 (TX)
    fut_df = api.taiwan_futures_institutional_investors(futures_id="TX", start_date=start_date, end_date=end_date)
    fut_df["net_oi"] = fut_df["long_open_interest_balance_volume"] - fut_df["short_open_interest_balance_volume"]

    f_tx = fut_df[fut_df["institutional_investors"].str.contains("外資", na=False)][["date", "net_oi"]].rename(columns={"net_oi": "foreign_tx_oi"})
    t_tx = fut_df[fut_df["institutional_investors"].str.contains("投信", na=False)][["date", "net_oi"]].rename(columns={"net_oi": "trust_tx_oi"})

    # 4. 合併資料並計算核心指標
    df = taiex.merge(foreign_spot, on="date", how="inner")
    df = df.merge(f_tx, on="date", how="inner")
    df = df.merge(t_tx, on="date", how="inner")
    df = df.sort_values("date").reset_index(drop=True)

    df["spot_5d"] = df["foreign_spot_billion"].rolling(5).sum()
    df["real_net_short"] = (-df["foreign_tx_oi"]) - df["trust_tx_oi"]

    for h in [5, 10, 20]:
        df[f"ret_{h}d"] = df["taiex_close"].shift(-h) / df["taiex_close"] - 1

    latest = df.iloc[-1]
    data_date = str(latest["date"])

    calendar_status, settlement_countdown = compute_settlement_info(data_date, cfg)
    alignment = compute_dual_investor_alignment(
        df,
        threshold=threshold,
        trading_days_to_settlement=settlement_countdown["remaining_trading_days"]
    )

    # 5. 歷史條件勝率回測
    spot_bullish = latest["spot_5d"] > 0
    if latest["real_net_short"] < 10000:
        short_zone = "safe"
        cond_short = df["real_net_short"] < 10000
    elif latest["real_net_short"] <= 18000:
        short_zone = "warning"
        cond_short = (df["real_net_short"] >= 10000) & (df["real_net_short"] <= 18000)
    else:
        short_zone = "danger"
        cond_short = df["real_net_short"] > 18000

    cond_spot = (df["spot_5d"] > 0) if spot_bullish else (df["spot_5d"] <= 0)
    matched = df[cond_spot & cond_short]

    backtest = {}
    for h in [5, 10, 20]:
        valid = matched[f"ret_{h}d"].dropna()
        if len(valid) > 0:
            wins = valid[valid > 0]
            losses = valid[valid <= 0]
            long_win_rate = round(len(wins) / len(valid) * 100, 1)
            avg_win = round(wins.mean() * 100, 2) if len(wins) > 0 else 0.0
            avg_loss = round(losses.mean() * 100, 2) if len(losses) > 0 else 0.0
            backtest[f"{h}d"] = {
                "samples": int(len(valid)),
                "long_win_rate": long_win_rate,
                "short_win_rate": round(100 - long_win_rate, 1),
                "avg_win_pct": avg_win,
                "avg_loss_pct": avg_loss
            }
        else:
            backtest[f"{h}d"] = {"samples": 0, "long_win_rate": 50.0, "short_win_rate": 50.0, "avg_win_pct": 0.0, "avg_loss_pct": 0.0}

    # 6. 輸出 data.json
    close_price = round(float(latest["taiex_close"]), 2)
    spot_1d = round(float(latest["foreign_spot_billion"]), 2)
    spot_5d = round(float(latest["spot_5d"]), 2)
    real_net_short = int(latest["real_net_short"])

    output = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "data_date": data_date,
        "taiex_close": close_price,
        "foreign_spot_1d": spot_1d,
        "foreign_spot_5d": spot_5d,
        "foreign_tx_oi": int(latest["foreign_tx_oi"]),
        "trust_tx_oi": int(latest["trust_tx_oi"]),
        "real_net_short": real_net_short,
        "short_zone": short_zone,
        "calendar_status": calendar_status,
        "settlement_countdown": settlement_countdown,
        "dual_investor_alignment": alignment,
        "backtest": backtest
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    # 7. 組合綜合訊號定調並發送 Telegram 重點提示
    if close_price < DEFENSE_LINE:
        signal_title = "⚠️ 觸發防守認錯線：建議停損／觀望"
        signal_desc = f"收盤價 ({close_price:,.0f}) 已跌破自訂防守位 ({DEFENSE_LINE:,})，依風控紀律強制降級做多訊號。"
    elif short_zone == "danger":
        signal_title = "🔴 真實空方壓力超標：偏空／嚴控風險"
        signal_desc = "外資減投信淨空差已突破 18,000 口歷史警戒線，須提防波段大幅回檔。"
    elif spot_5d > 0 and short_zone == "safe":
        signal_title = "🟢 籌碼偏多格局：拉回找買點"
        signal_desc = "外資近 5 日現貨買超，且期貨真實淨空差位於安全區。"
    elif spot_5d <= 0:
        signal_title = "🟡 外資現貨轉賣：保守震盪看待"
        signal_desc = "外資近 5 日現貨呈現賣超，追高風險增加，建議等待買盤回流。"
    else:
        signal_title = "🟡 籌碼中性偏多：留意空單警戒區"
        signal_desc = "現貨雖偏多，但真實淨空差已進入 10,000～18,000 口警戒區。"

    extra_lines = []
    if alignment["streak_days"] >= 1:
        rollover_tag = "（結算前夕留意轉倉）" if alignment["rollover_note"] else ""
        extra_lines.append(
            f"• 法人同向：{alignment['label']} (外 {alignment['foreign_delta']:+,} / 投 {alignment['trust_delta']:+,}){rollover_tag}"
        )

    sc = settlement_countdown
    if sc["show_in_telegram"]:
        extra_lines.append(
            f"• 結算倒數：<b>{sc['window_level']} {sc['window_label']}</b>，距 {sc['settlement_date']} 剩 <b>{sc['remaining_trading_days']}</b> 交易日"
        )
    else:
        extra_lines.append(
            f"• 結算倒數：距 {sc['settlement_date']} 剩 {sc['remaining_trading_days']} 交易日 ({sc['window_level']})"
        )

    if calendar_status["warning"]:
        extra_lines.append(f"• 行事曆提醒：{calendar_status['warning']}")

    bt10 = backtest["10d"]
    extra_block = "\n".join(extra_lines) + "\n" if extra_lines else ""

    tg_msg = (
        f"<b>📊 TXFlow 台指期籌碼日報 ({data_date})</b>\n\n"
        f"<b>{signal_title}</b>\n"
        f"{signal_desc}\n\n"
        f"• 加權指數：<code>{close_price:,.2f}</code> (防守線: {DEFENSE_LINE:,})\n"
        f"• 外資現貨 5 日：<code>{spot_5d:+.1f} 億</code> (單日 {spot_1d:+.1f} 億)\n"
        f"• 真實淨空差：<code>{real_net_short:,} 口</code>\n"
        f"{extra_block}"
        f"• 未來 10 日勝率：多 <b>{bt10['long_win_rate']}%</b> / 空 <b>{bt10['short_win_rate']}%</b> (樣本 {bt10['samples']} 次)\n\n"
        f"🔗 <a href='https://m9215423-a11y.github.io/txflow/'>點此開啟完整儀表板</a>"
    )
    send_telegram(tg_msg)

if __name__ == "__main__":
    main()
