import json
from datetime import datetime, timedelta
import pandas as pd
from FinMind.data import DataLoader

def main():
    api = DataLoader()
    end_date = datetime.now().strftime("%Y-%m-%d")
    start_date = (datetime.now() - timedelta(days=365 * 3)).strftime("%Y-%m-%d")

    print(f"Fetching data from {start_date} to {end_date}...")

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
    # 淨未平倉口數 = 多方未平倉口數 - 空方未平倉口數
    fut_df["net_oi"] = fut_df["long_open_interest_balance_volume"] - fut_df["short_open_interest_balance_volume"]
    
    f_tx = fut_df[fut_df["institutional_investors"].str.contains("外資", na=False)][["date", "net_oi"]].rename(columns={"net_oi": "foreign_tx_oi"})
    t_tx = fut_df[fut_df["institutional_investors"].str.contains("投信", na=False)][["date", "net_oi"]].rename(columns={"net_oi": "trust_tx_oi"})

    # 4. 合併資料並計算核心指標
    df = taiex.merge(foreign_spot, on="date", how="inner")
    df = df.merge(f_tx, on="date", how="inner")
    df = df.merge(t_tx, on="date", how="inner")
    df = df.sort_values("date").reset_index(drop=True)

    # 近 5 日外資現貨累計買賣超 (億)
    df["spot_5d"] = df["foreign_spot_billion"].rolling(5).sum()
    # 真實淨空差 = 外資淨空單 (-foreign_tx_oi) - 投信淨多單 (trust_tx_oi)
    df["real_net_short"] = (-df["foreign_tx_oi"]) - df["trust_tx_oi"]

    # 計算未來 5 / 10 / 20 交易日報酬率
    for h in [5, 10, 20]:
        df[f"ret_{h}d"] = df["taiex_close"].shift(-h) / df["taiex_close"] - 1

    latest = df.iloc[-1]

    # 5. 歷史條件勝率回測 (比對與今天相似的籌碼狀態)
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

    # 6. 輸出成 data.json
    output = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "data_date": str(latest["date"]),
        "taiex_close": round(float(latest["taiex_close"]), 2),
        "foreign_spot_1d": round(float(latest["foreign_spot_billion"]), 2),
        "foreign_spot_5d": round(float(latest["spot_5d"]), 2),
        "foreign_tx_oi": int(latest["foreign_tx_oi"]),
        "trust_tx_oi": int(latest["trust_tx_oi"]),
        "real_net_short": int(latest["real_net_short"]),
        "short_zone": short_zone,
        "backtest": backtest
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print("Successfully generated data.json:", output)

if __name__ == "__main__":
    main()
