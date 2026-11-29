import requests
uas = ["Yurim Lee yurimlee.dev@gmail.com", "StockRadar/1.0 (yurimlee.dev@gmail.com)", "Mozilla/5.0 (compatible; StockRadar/1.0; +https://yurimingly.github.io/stockradar-web/) yurimlee.dev@gmail.com"]
for ua in uas:
    for u in ["https://www.sec.gov/files/company_tickers.json", "https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json", "https://data.sec.gov/submissions/CIK0000320193.json"]:
        try:
            r = requests.get(u, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}, timeout=20)
            print(r.status_code, len(r.content), ua[:30], u)
        except Exception as e: print("ERR", ua[:30], u, e)
