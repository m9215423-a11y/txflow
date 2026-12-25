import os
import json
import requests
from datetime import datetime

CANDIDATE_URLS = [
    "https://www.taifex.com.tw/cht/5/delivDate.do",
    "https://www.twse.com.tw/zh/holidaySchedule/holidaySchedule.html"
]

def send_telegram(message: str):
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        print("未設定 Telegram 金鑰，跳過推播。")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    requests.post(
        url,
        json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
        timeout=15
    )

def main():
    today = datetime.now()
    next_year = today.year + 1

    cfg = {}
    if os.path.exists("calendar_config.json"):
        with open("calendar_config.json", "r", encoding="utf-8") as f:
            cfg = json.load(f)

    cfg_year = int(cfg.get("calendar_year", 0) or 0)
    # 若已維護到明年或更晚，且不是 11-12 月手動測試，就不打擾
    if cfg_year >= next_year and os.environ.get("FORCE_CHECK") != "1":
        print(f"行事曆已維護至 {cfg_year} 年，無需提醒。")
        return

    reachable = []
    for url in CANDIDATE_URLS:
        try:
            resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200:
                reachable.append(url)
        except Exception:
            pass

    if reachable:
        links = "\n".join(f"• {u}" for u in reachable)
        msg = (
            f"<b>🗓 TXFlow 行事曆更新提醒</b>\n\n"
            f"目前 <code>calendar_config.json</code> 僅維護至 <b>{cfg_year or '未知'}</b> 年。\n"
            f"已偵測到官方公告頁可連線，請抽空核對 <b>{next_year}</b> 年結算與休市日：\n"
            f"{links}"
        )
    else:
        msg = (
            f"<b>⚠️ TXFlow 行事曆自動抓取失敗</b>\n\n"
            f"目前 <code>calendar_config.json</code> 僅維護至 <b>{cfg_year or '未知'}</b> 年，"
            f"且自動連線期交所／證交所皆未成功。\n"
            f"系統已保留原本備援推算，請手動開啟官方公告核對 <b>{next_year}</b> 年清單。"
        )
    send_telegram(msg)

if __name__ == "__main__":
    main()
