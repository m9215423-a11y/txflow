import os
import json
import requests
from datetime import datetime, timedelta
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

def main():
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
        "data_date": str(latest["date"]),
        "taiex_close": close_price,
        "foreign_spot_1d": spot_1d,
        "foreign_spot_5d": spot_5d,
        "foreign_tx_oi": int(latest["foreign_tx_oi"]),
        "trust_tx_oi": int(latest["trust_tx_oi"]),
        "real_net_short": real_net_short,
        "short_zone": short_zone,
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

    bt10 = backtest["10d"]
    tg_msg = (
        f"<b>📊 TXFlow 台指期籌碼日報 ({latest['date']})</b>\n\n"
        f"<b>{signal_title}</b>\n"
        f"{signal_desc}\n\n"
        f"• 加權指數：<code>{close_price:,.2f}</code> (防守線: {DEFENSE_LINE:,})\n"
        f"• 外資現貨 5 日：<code>{spot_5d:+.1f} 億</code> (單日 {spot_1d:+.1f} 億)\n"
        f"• 真實淨空差：<code>{real_net_short:,} 口</code>\n"
        f"• 未來 10 日勝率：多 <b>{bt10['long_win_rate']}%</b> / 空 <b>{bt10['short_win_rate']}%</b> (樣本 {bt10['samples']} 次)\n\n"
        f"🔗 <a href='https://m9215423-a11y.github.io/txflow/'>點此開啟完整儀表板</a>"
    )
    send_telegram(tg_msg)

if __name__ == "__main__":
    main()
