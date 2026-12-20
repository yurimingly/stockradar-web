"""GitHub Actions에서 20분마다 돌면서 웹앱이 읽을 데이터를 미리 받아 data/ 에 저장.
아이폰 사파리는 Yahoo·CNN·구글뉴스를 직접 못 불러서(CORS) 이렇게 미리 받아둔다.
지표 계산·문구는 안드로이드 앱(Data.kt)과 똑같이 맞춤.

data/
  quotes.json          모든 종목 시세 + 환율 (매번)
  c/<SYM>.i.json       5일치 15분봉 (매번)
  c/<SYM>.d.json       2년치 일봉 (3시간마다)
  c/<SYM>.w.json       전체 기간 주봉 (하루 1번)
  s/<SYM>.json         주요 지표(안드로이드와 같은 문구)·회사 정보·ETF 보유 종목 (12시간마다)
  metrics.json         종목별 원시 지표 모음 (섹터 비교·비교 표·대가 점수용)
  vh/<SYM>.json        연도별 PER·PBR·PSR 추이 (하루 1번)
  n/<SYM>.json         뉴스 국내·해외·기업분석 (2시간마다)
  h/<SYM>.json         지수·VIX·채권 등 전체 기간 일봉 (하루 1번, 백테스트용)
  fg.json / fgh.json   CNN 공포·탐욕 현재값 / 과거값
  sp500.json           S&P 500 구성 종목·변경 내역·시총 (3시간마다)
  disc.json            종목 발굴 (화제·스크리너·전문가 기사·전문가 픽 랭킹) (30분마다)
  hub.json             뉴스 모아보기 (미국·국내 증시·기업분석 연재) (30분마다)
  meta.json            각 항목을 언제 받았는지
"""
import bisect, json, os, re, sys, time, urllib.parse, xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor
import requests

OUT = "data"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept": "*/*", "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"})
NOW = time.time()
HIST_SYMS = ["^GSPC", "^IXIC", "^KS11", "^VIX", "TLT", "HYG", "IEF", "RSP", "SPY"]
INDEX_SYMS = ["^GSPC", "^IXIC", "^KS11", "^VIX", "KRW=X"]

def fname(sym): return sym.replace("^", "_").replace("=", "-")
def path(*p): return os.path.join(OUT, *p)
def save(p, obj):
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
def load(p, d=None):
    try: return json.load(open(p, encoding="utf-8"))
    except Exception: return d

meta = load(path("meta.json"), {})
DATA_VER = 2   # 올리면 긴 기간 차트(주봉·전체 일봉)를 한 번 다시 받음
if meta.get("ver") != DATA_VER:
    meta = {k: v for k, v in meta.items() if not k.startswith(("w:", "h:", "fgh"))}
    meta["ver"] = DATA_VER
def stale(key, sec): return NOW - meta.get(key, 0) > sec
def mark(key): meta[key] = int(NOW)
def is_kr(s): return s.endswith(".KS") or s.endswith(".KQ")

def get(url, **kw):
    for i in range(3):
        try:
            r = S.get(url, timeout=20, **kw)
            if r.status_code == 429: time.sleep(3 + i * 5); continue
            return r
        except Exception:
            time.sleep(2)
    return None

def rnd(v):
    if v is None: return None
    return float(f"{v:.6g}")

# ───────── 포맷 (안드로이드 Data.kt와 같은 모양) ─────────
def f2(v): return f"{v:,.2f}"
def f1(v): return f"{v:,.1f}"
def pct_str(v): return ("+" if v > 0 else "") + f"{v:.2f}%"
def pct1(v): return f"{v * 100:.1f}%"
def krw_big(w):
    a = abs(w)
    if a >= 1e12: return f1(w / 1e12) + "조원"
    if a >= 1e8: return f"{w / 1e8:,.0f}억원"
    return f"{w:,.0f}원"
def big(v, rate, kr=False):
    if kr: return krw_big(v)
    a = abs(v)
    usd = f2(v / 1e12) + "T" if a >= 1e12 else f2(v / 1e9) + "B" if a >= 1e9 else f1(v / 1e6) + "M" if a >= 1e6 else f"{v:,.0f}"
    return "$" + usd + (f" (약 {krw_big(v * rate)})" if rate > 0 else "")
def cash(v, kr): return f"{v:,.0f}원" if kr else "$" + f2(v)

# ───────── Yahoo ─────────
def chart(sym, rng, iv):
    # range=max 로 부르면 Yahoo가 일봉·주봉 대신 월봉·분기봉을 줄 때가 있어서, 긴 기간은 시작~끝 날짜로 요청
    span = {"max": None, "10y": 3653, "5y": 1827}.get(rng, -1)
    q = f"range={rng}" if span == -1 else f"period1={-2208988800 if span is None else int(NOW - span * 86400)}&period2={int(NOW) + 86400}"
    r = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?{q}&interval={iv}&includePrePost=false")
    if not r or r.status_code != 200: return None
    try: res = r.json()["chart"]["result"][0]
    except Exception: return None
    m = res.get("meta", {})
    ts = res.get("timestamp") or []
    cl = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    gaps = sorted(b - a for a, b in zip(ts, ts[1:]))
    want = {"1d": 4, "1wk": 10}.get(iv)
    if want and gaps and gaps[len(gaps) // 2] > want * 86400: return None   # 월봉 등으로 바뀌어 온 데이터는 버림
    t, c = [], []
    for a, b in zip(ts, cl):
        if b is not None: t.append(a); c.append(rnd(b))
    return {"t": t, "c": c, "m": {"price": m.get("regularMarketPrice"), "prev": m.get("chartPreviousClose") or m.get("previousClose"),
            "name": m.get("longName") or m.get("shortName"), "h52": m.get("fiftyTwoWeekHigh"), "l52": m.get("fiftyTwoWeekLow"),
            "hi": m.get("regularMarketDayHigh"), "lo": m.get("regularMarketDayLow"), "vol": m.get("regularMarketVolume"),
            "time": m.get("regularMarketTime"), "cur": m.get("currency")}}

CRUMB = None
def crumb():
    global CRUMB
    for seed in ["https://fc.yahoo.com", "https://finance.yahoo.com/quote/AAPL"]:
        get(seed, allow_redirects=True)
        r = get("https://query2.finance.yahoo.com/v1/test/getcrumb")
        if r and r.status_code == 200 and r.text.strip() and "<" not in r.text and len(r.text) < 40:
            CRUMB = r.text.strip(); return CRUMB
    return None
def cq(): return f"&crumb={urllib.parse.quote(CRUMB)}" if CRUMB else ""

QFIELDS = {"price": "regularMarketPrice", "chg": "regularMarketChange", "pct": "regularMarketChangePercent", "prev": "regularMarketPreviousClose",
           "cap": "marketCap", "name": "longName", "sname": "shortName", "state": "marketState", "vol": "regularMarketVolume",
           "pre": "preMarketPrice", "prePct": "preMarketChangePercent", "post": "postMarketPrice", "postPct": "postMarketChangePercent",
           "high52": "fiftyTwoWeekHigh", "low52": "fiftyTwoWeekLow", "pe": "trailingPE", "fpe": "forwardPE", "time": "regularMarketTime",
           "dayHigh": "regularMarketDayHigh", "dayLow": "regularMarketDayLow", "divRate": "dividendRate", "divTrail": "trailingAnnualDividendYield"}

def quotes(syms):
    out = {}
    for i in range(0, len(syms), 50):
        part = syms[i:i + 50]
        r = get("https://query1.finance.yahoo.com/v7/finance/quote?symbols=" + urllib.parse.quote(",".join(part)) + cq())
        ok = False
        if r and r.status_code == 200:
            try:
                for q in r.json()["quoteResponse"]["result"]:
                    out[q["symbol"]] = {k: q.get(v) for k, v in QFIELDS.items()}
                ok = True
            except Exception: pass
        if not ok:
            def one(s):
                c = chart(s, "5d", "1d")
                if c and c["m"]["price"]:
                    p, pv = c["m"]["price"], (c["c"][-2] if len(c["c"]) >= 2 else c["m"]["prev"])
                    out[s] = {"price": p, "prev": pv, "chg": p - pv if pv else None, "pct": (p / pv - 1) * 100 if pv else None, "name": c["m"]["name"]}
            with ThreadPoolExecutor(6) as ex: list(ex.map(one, part))
    return out

def raw(o, k):
    if not isinstance(o, dict): return None
    v = o.get(k)
    if isinstance(v, dict): v = v.get("raw")
    if isinstance(v, (int, float)) and v == v and abs(v) != float("inf"): return float(v)
    return None
def fmtv(o, k):
    if not isinstance(o, dict): return None
    v = o.get(k)
    return v.get("fmt") if isinstance(v, dict) and v.get("fmt") else None

def timeseries(sym, types, years):
    now = int(NOW); frm = now - years * 365 * 86400
    r = get(f"https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{urllib.parse.quote(sym)}?type={','.join(types)}&period1={frm}&period2={now}" + cq())
    if not r or r.status_code != 200: return {}
    out = {}
    try:
        for o in r.json()["timeseries"]["result"]:
            tp = (o.get("meta") or {}).get("type", [None])[0]
            arr = o.get(tp) or []
            out[tp] = sorted([(e["asOfDate"], e["reportedValue"]["raw"]) for e in arr if e and e.get("reportedValue")], key=lambda x: x[0])
    except Exception: pass
    return out

def fundamentals_ttm(sym):
    s = timeseries(sym, ["quarterlyDilutedEPS", "quarterlyBasicEPS", "quarterlyNetIncome", "quarterlyTotalRevenue", "quarterlyStockholdersEquity",
                         "quarterlyOrdinarySharesNumber", "annualDilutedEPS", "annualNetIncome", "annualTotalRevenue", "annualStockholdersEquity",
                         "annualOrdinarySharesNumber"], 3)
    def vals(k): return [v for _, v in s.get(k, [])]
    def ttm(q, a):
        qv = vals(q)
        if len(qv) >= 4: return sum(qv[-4:])
        av = vals(a); return av[-1] if av else None
    def last(q, a):
        qv = vals(q) or vals(a); return qv[-1] if qv else None
    ni = ttm("quarterlyNetIncome", "annualNetIncome"); rev = ttm("quarterlyTotalRevenue", "annualTotalRevenue")
    eq = last("quarterlyStockholdersEquity", "annualStockholdersEquity"); sh = last("quarterlyOrdinarySharesNumber", "annualOrdinarySharesNumber")
    eps = ttm("quarterlyDilutedEPS", "annualDilutedEPS")
    if eps is None and len(vals("quarterlyBasicEPS")) >= 4: eps = sum(vals("quarterlyBasicEPS")[-4:])
    if eps is None and ni is not None and sh: eps = ni / sh
    out = {}
    if eps is not None: out["eps"] = eps
    if eq is not None and sh: out["bvps"] = eq / sh
    if ni is not None and eq and eq > 0: out["roe"] = ni / eq
    if ni is not None and rev and rev > 0: out["pm"] = ni / rev
    if rev is not None: out["rev"] = rev
    if ni is not None: out["ni"] = ni
    return out

def valuation_history(sym):
    s = timeseries(sym, ["annualDilutedEPS", "annualTotalRevenue", "annualStockholdersEquity", "annualDilutedAverageShares"], 7)
    by = {}
    for tp, arr in s.items():
        for d, v in arr: by.setdefault(d, {})[tp] = v
    px = chart(sym, "10y", "1mo")
    if not px or not px["c"]: return []
    rows = []
    for d in sorted(by):
        f = by[d]
        t = int(time.mktime(time.strptime(d, "%Y-%m-%d")))
        idx = max([i for i, x in enumerate(px["t"]) if x <= t + 5 * 86400], default=-1)
        if idx < 0: continue
        p = px["c"][idx]
        eps, sh, eq, rev = f.get("annualDilutedEPS"), f.get("annualDilutedAverageShares"), f.get("annualStockholdersEquity"), f.get("annualTotalRevenue")
        per = p / eps if eps and eps > 0 else None
        pbr = p * sh / eq if sh and eq and eq > 0 else None
        psr = p * sh / rev if sh and rev and rev > 0 else None
        if per or pbr or psr: rows.append([d[:4], per, pbr, psr])
    return rows[-5:]

REC = {"strong_buy": "적극 매수", "buy": "매수", "hold": "보유 (중립)", "underperform": "비중 축소", "sell": "매도"}

def summary(sym, etf, rate, price):
    kr = is_kr(sym)
    mods = "price,summaryDetail,defaultKeyStatistics,fundProfile,topHoldings,fundPerformance,assetProfile" if etf else \
        "price,summaryDetail,defaultKeyStatistics,financialData,calendarEvents,assetProfile"
    r = get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(sym)}?modules={mods}" + cq())
    if not r or r.status_code != 200: return None
    try: res = r.json()["quoteSummary"]["result"][0]
    except Exception: return None
    pr, sd, ks, fd = res.get("price") or {}, res.get("summaryDetail") or {}, res.get("defaultKeyStatistics") or {}, res.get("financialData") or {}
    ce, ap, fp, th = res.get("calendarEvents") or {}, res.get("assetProfile") or {}, res.get("fundProfile") or {}, res.get("topHoldings") or {}
    stats, prof, rw, holdings = [], [], {}, []
    g = [""]
    def add(l, v):
        if v not in (None, ""): stats.append([g[0], l, v])
    def addp(l, v):
        if v not in (None, ""): prof.append([l, v])
    def put(k, v):
        if v is not None and v == v and abs(v) != float("inf"): rw[k] = v
    if not price: price = raw(pr, "regularMarketPrice") or 0
    if not etf:
        cap = raw(pr, "marketCap")
        pb_raw = raw(ks, "priceToBook")
        if pb_raw is not None and not (0.05 <= pb_raw <= 300): pb_raw = None
        need_ex = raw(sd, "trailingPE") is None or raw(ks, "trailingEps") is None or pb_raw is None or raw(fd, "returnOnEquity") is None or raw(fd, "profitMargins") is None
        ex = fundamentals_ttm(sym) if need_ex else {}
        eps = raw(ks, "trailingEps") if raw(ks, "trailingEps") is not None else ex.get("eps")
        pe = raw(sd, "trailingPE") or (price / eps if eps and eps > 0 and price > 0 else None)
        bvps = raw(ks, "bookValue") or ex.get("bvps")
        pb = pb_raw
        if pb is None and ex.get("bvps") and ex["bvps"] > 0 and price > 0:
            x = price / ex["bvps"]; pb = x if 0.05 <= x <= 300 else None
        roe = raw(fd, "returnOnEquity") if raw(fd, "returnOnEquity") is not None else ex.get("roe")
        pm = raw(fd, "profitMargins") if raw(fd, "profitMargins") is not None else ex.get("pm")
        rev = raw(fd, "totalRevenue") or ex.get("rev")
        fcf = raw(fd, "freeCashflow")
        ey = eps / price if eps is not None and price > 0 else (1 / pe if pe else None)
        fcfy = fcf / cap if fcf is not None and cap else None
        put("pe", pe); put("fpe", raw(sd, "forwardPE") or raw(ks, "forwardPE"))
        put("pb", pb); put("peg", raw(ks, "pegRatio") or raw(ks, "trailingPegRatio"))
        put("psr", raw(sd, "priceToSalesTrailing12Months") or (cap / rev if cap and rev and rev > 0 else None)); put("evebitda", raw(ks, "enterpriseToEbitda"))
        put("roe", roe); put("roa", raw(fd, "returnOnAssets"))
        put("de", raw(fd, "debtToEquity")); put("cr", raw(fd, "currentRatio")); put("qr", raw(fd, "quickRatio"))
        put("fcf", fcf); put("fcfy", fcfy); put("ey", ey)
        put("pm", pm); put("gm", raw(fd, "grossMargins")); put("om", raw(fd, "operatingMargins"))
        put("rg", raw(fd, "revenueGrowth")); put("eg", raw(fd, "earningsGrowth"))
        put("cap", cap); put("capUsd", (cap / rate if rate > 0 and cap else None) if kr else cap); put("eps", eps); put("dy", raw(sd, "dividendYield")); put("payout", raw(sd, "payoutRatio"))
        put("insider", raw(ks, "heldPercentInsiders")); put("beta", raw(sd, "beta")); put("feps", raw(ks, "forwardEps"))
        put("drate", raw(sd, "dividendRate")); d5 = raw(sd, "fiveYearAvgDividendYield"); put("dy5", d5 / 100 if d5 is not None else None)
        put("exdiv", raw(sd, "exDividendDate")); put("divdate", raw(ce.get("dividendDate") if isinstance(ce.get("dividendDate"), dict) else {"raw": ce.get("dividendDate")}, "raw"))
        put("price", price if price > 0 else None)

        g[0] = "💰 가격 수준 (밸류에이션)"
        add("시가총액", big(cap, rate, kr) if cap else None)
        add("PER", f2(pe) if pe else ("적자 (계산 불가)" if (eps or 0) < 0 else None))
        add("선행 PER", fmtv(sd, "forwardPE") or fmtv(ks, "forwardPE"))
        pg = raw(ks, "pegRatio") or raw(ks, "trailingPegRatio"); add("PEG", f2(pg) if pg is not None else None)
        add("PBR", f2(pb) if pb else None)
        add("PSR", fmtv(sd, "priceToSalesTrailing12Months"))
        add("EV/EBITDA", fmtv(ks, "enterpriseToEbitda"))
        add("EV/매출", fmtv(ks, "enterpriseToRevenue"))
        g[0] = "🧾 이익 (주당 지표)"
        add("EPS (주당순이익)", cash(eps, kr) if eps is not None else None)
        fe = raw(ks, "forwardEps"); add("선행 EPS", cash(fe, kr) if fe is not None else None)
        add("이익수익률 (EPS ÷ 주가)", pct1(ey) if ey is not None else None)
        add("BPS (주당순자산)", cash(bvps, kr) if bvps is not None else None)
        g[0] = "📈 성장성"
        add("매출 (최근 12개월)", big(rev, rate, kr) if rev else None)
        add("매출 성장률 (전년 대비)", fmtv(fd, "revenueGrowth"))
        add("이익 성장률 (전년 대비)", fmtv(fd, "earningsGrowth"))
        g[0] = "🏭 수익성"
        add("매출총이익률", fmtv(fd, "grossMargins")); add("영업이익률", fmtv(fd, "operatingMargins"))
        add("순이익률", pct1(pm) if pm is not None else None)
        add("ROE (자기자본이익률)", pct1(roe) if roe is not None else None)
        add("ROA (총자산이익률)", fmtv(fd, "returnOnAssets"))
        g[0] = "🏦 재무 건전성"
        de = raw(fd, "debtToEquity"); add("부채비율 (부채/자본)", f1(de) + "%" if de is not None else None)
        add("유동비율", fmtv(fd, "currentRatio")); add("당좌비율", fmtv(fd, "quickRatio"))
        tc = raw(fd, "totalCash"); add("보유 현금", big(tc, rate, kr) if tc else None)
        td = raw(fd, "totalDebt"); add("총부채", big(td, rate, kr) if td else None)
        add("잉여현금흐름", big(fcf, rate, kr) if fcf is not None else None)
        add("FCF 수익률", pct1(fcfy) if fcfy is not None else None)
        g[0] = "💵 주주환원"
        add("배당수익률", fmtv(sd, "dividendYield") or "배당 없음")
        po = raw(sd, "payoutRatio"); add("배당성향", pct1(po) if po and po > 0 else None)
        dr = raw(sd, "dividendRate"); add("연 배당금 (1주당)", cash(dr, kr) if dr and dr > 0 else None)
        add("5년 평균 배당수익률", f2(d5) + "%" if d5 is not None else None)
        g[0] = "👥 수급·변동성"
        add("베타 (시장 대비 변동성)", fmtv(sd, "beta")); add("공매도 비율 (유통주식 대비)", fmtv(ks, "shortPercentOfFloat"))
        add("내부자 보유", fmtv(ks, "heldPercentInsiders")); add("기관 보유", fmtv(ks, "heldPercentInstitutions"))
        g[0] = "🎯 애널리스트 전망"
        tg = raw(fd, "targetMeanPrice")
        if tg and price > 0: add("애널리스트 평균 목표가", cash(tg, kr) + " (" + pct_str((tg / price - 1) * 100) + ")")
        lo, hi = raw(fd, "targetLowPrice"), raw(fd, "targetHighPrice")
        if lo is not None and hi is not None: add("목표가 범위", cash(lo, kr) + " ~ " + cash(hi, kr))
        rk = fd.get("recommendationKey") or ""
        if rk and rk != "none":
            n = raw(fd, "numberOfAnalystOpinions")
            add("투자의견 컨센서스", REC.get(rk, rk) + (f" · {int(n)}명" if n else ""))
        try: add("다음 실적 발표 (예정)", ce["earnings"]["earningsDate"][0]["fmt"])
        except Exception: pass
    else:
        put("dy", raw(sd, "yield")); put("price", price if price > 0 else None)
        tr = (res.get("fundPerformance") or {}).get("trailingReturns") or {}
        fe = fp.get("feesExpensesInvestment") or {}
        er = raw(fe, "annualReportExpenseRatio")
        put("ytd", raw(tr, "ytd")); put("r1y", raw(tr, "oneYear")); put("r3y", raw(tr, "threeYear")); put("r5y", raw(tr, "fiveYear"))
        ta = raw(sd, "totalAssets"); put("er", er); put("aum", (ta / rate if kr and rate > 0 else ta) if ta else None)
        g[0] = "📈 ETF 수익률"
        for lab, k in [("연초 대비 수익률", "ytd"), ("1년 수익률", "oneYear"), ("3년 연평균 수익률", "threeYear"), ("5년 연평균 수익률", "fiveYear")]:
            v = raw(tr, k); add(lab, pct_str(v * 100) if v is not None else None)
        g[0] = "🧺 ETF 정보"
        add("운용자산", big(ta, rate, kr) if ta else None); add("분배금 수익률", fmtv(sd, "yield"))
        add("총보수 (연)", fmtv(fe, "annualReportExpenseRatio")); add("운용사", fp.get("family")); add("베타 (3년)", fmtv(ks, "beta3Year"))
        for h in th.get("holdings") or []:
            p = raw(h, "holdingPercent")
            if p is not None: holdings.append([h.get("symbol") or "", h.get("holdingName") or h.get("symbol") or "", p])
    addp("섹터", ap.get("sector")); addp("업종", ap.get("industry")); addp("국가", ap.get("country"))
    if ap.get("country"): rw["us"] = 1.0 if ap["country"] == "United States" else 0.0
    if ap.get("fullTimeEmployees"): addp("직원 수", f"{int(ap['fullTimeEmployees']):,}명")
    addp("웹사이트", ap.get("website"))
    return {"stats": stats, "prof": prof, "about": (ap.get("longBusinessSummary") or "")[:2500], "raw": rw, "holdings": holdings,
            "industry": ((ap.get("sector") or "") + " " + (ap.get("industry") or "")).strip()}

# ───────── 한국 ETF 구성 종목 (Yahoo에 없을 때) ─────────
def num(v):
    if isinstance(v, (int, float)): return float(v)
    if isinstance(v, str):
        try: return float(v.replace(",", "").replace("%", "").replace("$", "").strip())
        except Exception: return None
    return None
def scan_json(root):
    best = []
    def visit(x):
        nonlocal best
        if isinstance(x, dict):
            for v in x.values(): visit(v)
        elif isinstance(x, list):
            got = []
            for o in x:
                if not isinstance(o, dict): visit(o); continue
                name = code = ""; w = None
                for k, v in o.items():
                    lk = k.lower()
                    if ("name" in lk or "nm" in lk) and isinstance(v, str) and not name: name = v
                    elif ("code" in lk or "symbol" in lk or lk == "cd") and isinstance(v, str) and not code: code = v
                    elif any(t in lk for t in ("weight", "ratio", "percent", "rate", "wght")) and "change" not in lk and "fluct" not in lk and w is None: w = num(v)
                if name and w is not None and 0 < w <= 100: got.append([code, name, w])
                else: visit(o)
            if len(got) > len(best): best = got
    visit(root)
    if not best: return []
    scale = sum(b[2] for b in best) > 1.5
    return [[c, n, w / 100 if scale else w] for c, n, w in best]
def ranked_text(html):
    text = re.sub(r"<script.*?</script>|<style.*?</style>", "", html, flags=re.S)
    text = re.sub(r"<[^>]+>", "\n", text).replace("&amp;", "&").replace("&nbsp;", " ")
    starts = [text.find(k) for k in ("상위 보유종목", "상위 보유 종목", "보유종목", "보유 비율") if text.find(k) >= 0]
    if not starts: return []
    lines = [l.strip() for l in text[min(starts):].split("\n") if l.strip()]
    out, i, expect = [], 0, 1
    while i < len(lines) and len(out) < 20:
        if lines[i] == str(expect):
            j, name, code, pct = i + 1, "", "", None
            while j < len(lines) and j <= i + 6:
                l = lines[j]; m = re.search(r"(\d+(?:\.\d+)?)%$", l)
                if m:
                    pct = float(m.group(1)); rest = l[: m.start()].strip()
                    for w in dict.fromkeys(rest.split()):
                        if re.fullmatch(r"[0-9A-Z]{5,6}", w): code = w
                        elif len(w) > 1 and w != str(expect): name = (name + " " + w).strip()
                    break
                if re.fullmatch(r"[0-9A-Z]{5,6}", l): code = code or l
                elif not name: name = l
                j += 1
            if pct is not None:
                out.append([code, name or code, pct / 100]); expect += 1; i = j + 1; continue
        i += 1
    return out
def kr_etf_holdings(sym):
    code = sym.split(".")[0]
    tries = [(f"https://m.stock.naver.com/api/stock/{code}/integration", "json", "네이버 증권"),
             (f"https://m.stock.naver.com/api/stock/{code}/etfAnalysis", "json", "네이버 증권"),
             (f"https://m.stock.naver.com/domestic/stock/{code}/total", "next", "네이버 증권"),
             (f"https://stockhub.kr/etf/{code}", "rank", "stockhub.kr")]
    for url, kind, src in tries:
        r = get(url)
        if not r or r.status_code != 200 or not r.text: continue
        try:
            if kind == "json": items = scan_json(r.json())
            elif kind == "next":
                m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
                items = scan_json(json.loads(m.group(1))) if m else []
            else: items = ranked_text(r.text)
            items = [x for x in items if x[2] > 0 and x[1]]
            if len(items) >= 2: return sorted(items, key=lambda x: -x[2]), src
        except Exception: pass
    return None, None

# ───────── 뉴스 ─────────
def rss(url):
    r = get(url)
    if not r or r.status_code != 200: return []
    try:
        root = ET.fromstring(r.content)
        out = []
        for it in root.iter("item"):
            src = (it.findtext("source") or "").strip()
            t = (it.findtext("title") or "").strip()
            if src and t.endswith(" - " + src): t = t[: -len(src) - 3]
            try: ts = int(parsedate_to_datetime(it.findtext("pubDate") or "").timestamp() * 1000)
            except Exception: ts = 0
            desc = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", it.findtext("description") or "")).strip()[:300]
            if t: out.append({"title": t, "link": (it.findtext("link") or "").strip(), "src": src, "time": ts, "desc": desc})
        return sorted(out, key=lambda x: -x["time"])[:15]
    except Exception: return []
def gnews(q, en=False):
    return rss(f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=en-US&gl=US&ceid=US:en" if en
               else f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=ko&gl=KR&ceid=KR:ko")
def clean_name(ko): return re.sub(r"[()]", " ", ko).strip()
def has_hangul(s): return any("가" <= ch <= "힣" for ch in s)
def news_korean(st):
    c = clean_name(st["ko"]); return gnews((c if has_hangul(c) else st["t"]) + " 주가")
def news_english(t):
    return rss(f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.parse.quote(t)}&region=US&lang=en-US") or gnews(t + " stock", True)
def news_analysis(st):
    c = clean_name(st["ko"]); n = c if has_hangul(c) else st["t"]
    return gnews(f'"{n}" (기업분석 OR 심층분석 OR 분석 OR 리포트)')

# ───────── S&P 500 ─────────
GICS = {"Information Technology": "정보기술", "Health Care": "헬스케어", "Financials": "금융", "Consumer Discretionary": "경기소비재",
        "Communication Services": "커뮤니케이션", "Industrials": "산업재", "Consumer Staples": "필수소비재", "Energy": "에너지",
        "Utilities": "유틸리티", "Real Estate": "부동산", "Materials": "소재"}
def wclean(h):
    h = re.sub(r"<sup.*?</sup>", "", h, flags=re.S); h = re.sub(r"<[^>]+>", "", h)
    return re.sub(r"\s+", " ", h.replace("&amp;", "&").replace("&#160;", " ").replace("&nbsp;", " ").replace("&#39;", "'").replace("&quot;", '"')).strip()
def wrows(table):
    return [r for r in ([wclean(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)] for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)) if r]
def table_with_id(html, id_):
    i = html.find(f'id="{id_}"')
    if i < 0: return None
    s = html.rfind("<table", 0, i); e = html.find("</table>", i)
    return html[s:e] if s >= 0 and e >= 0 else None
def sp500():
    r = get("https://en.wikipedia.org/w/api.php?action=parse&page=List_of_S%26P_500_companies&prop=text&format=json&formatversion=2")
    if not r or r.status_code != 200: return None
    html = r.json()["parse"]["text"]
    ysym = lambda s: s.strip().replace(".", "-")
    members = [[ysym(c[0]), c[1], c[2], c[3], c[5]] for c in wrows(table_with_id(html, "constituents") or "") if len(c) >= 6]
    changes, last = [], ""
    for c in wrows(table_with_id(html, "changes") or ""):
        if len(c) >= 6: last = c[0]; changes.append([c[0], ysym(c[1]), c[2], ysym(c[3]), c[4], c[5]])
        elif len(c) == 5: changes.append([last, ysym(c[0]), c[1], ysym(c[2]), c[3], c[4]])
    return (members, changes[:80]) if len(members) >= 400 else None

# ───────── 종목별 매수 타이밍 신호 (안드로이드 Signals.price 와 같은 계산) ─────────
def rsi(c, n=14):
    if len(c) <= n + 1: return None
    g = l = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]
        if d > 0: g += d
        else: l -= d
    g /= n; l /= n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n; l = (l * (n - 1) + max(-d, 0)) / n
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)
def ma(c, n): return sum(c[-n:]) / n if len(c) >= n else None

def price_signals(daily, weekly, px, is_index=False, sym=""):
    """[이름, 값, 상태] 상태: 2 매수 구간 · 1 관심 · 0 해당 없음 · -1 과열"""
    out = []
    if daily:
        r = rsi(daily)
        if r is not None: out.append(["RSI 일봉", f"{r:.0f}", 2 if r <= 30 else 1 if r <= 40 else -1 if r >= 70 else 0])
    if weekly:
        r = rsi(weekly)
        if r is not None: out.append(["RSI 주봉", f"{r:.0f}", 2 if r <= 35 else 1 if r <= 45 else -1 if r >= 70 else 0])
    hi = max([max(x) for x in (weekly, daily) if x] or [0])
    if hi > 0:
        dd = (px / hi - 1) * 100
        if is_index:
            avg = -20.0 if sym in ("^IXIC", "^NDX", "QQQ", "QQQM") else -14.0
            out.append(["MDD", f"{dd:.1f}%", 2 if dd <= avg else 1 if dd <= avg / 2 else 0])
        else: out.append(["MDD", f"{dd:.1f}%", 2 if dd <= -30 else 1 if dd <= -20 else 0])
    m = ma(daily, 200) if daily else None
    if m:
        gap = (px / m - 1) * 100
        out.append(["200일선", f"{gap:+.1f}%", 2 if gap <= -5 else 1 if gap < 0 else -1 if gap > 25 else 0])
    m = ma(weekly, 200) if weekly else None
    if m:
        gap = (px / m - 1) * 100
        out.append(["200주선", f"{gap:+.1f}%", 2 if gap <= 3 else 1 if gap <= 10 else 0])
    return out

def closes_since(f, days):
    d = load(f)
    if not d or not d.get("t"): return None
    cut = NOW - days * 86400
    return [c for t, c in zip(d["t"], d["c"]) if t >= cut and c is not None]

BENCH = ["^GSPC", "^IXIC", "^KS11"]
HIST_DIR = "history/signals"   # 주별 기록은 main 브랜치에 커밋해서 영구 보관

def weekly_snapshot(rows, bench):
    """매주 한 번(한국시간 기준 그 주 첫 실행) 신호 초록 1개 이상 종목과 그때 가격을 저장 → 나중에 수익률로 '맞았는지' 확인"""
    kst = time.gmtime(NOW + 9 * 3600)
    y, w, _ = __import__("datetime").date(kst.tm_year, kst.tm_mon, kst.tm_mday).isocalendar()
    key = f"{y}-W{w:02d}"
    os.makedirs(HIST_DIR, exist_ok=True)
    idx_path = os.path.join(HIST_DIR, "index.json")
    idx = load(idx_path, []) or []
    if any(x["week"] == key for x in idx): return
    snap = {sym: {"n": r["n"], "my": r["my"], "sp": r["sp"], "p": r["p"], "g": sum(1 for x in r["s"] if x[2] == 2),
                  "y": sum(1 for x in r["s"] if x[2] == 1), "s": r["s"]}
            for sym, r in rows.items() if any(x[2] == 2 for x in r["s"]) and r.get("p")}
    date = time.strftime("%Y-%m-%d", kst)
    save(os.path.join(HIST_DIR, key + ".json"), {"week": key, "date": date, "at": int(NOW * 1000), "bench": bench, "rows": snap})
    idx.insert(0, {"week": key, "date": date, "count": len(snap), "g5": sum(1 for r in snap.values() if r["g"] >= 5)})
    save(idx_path, idx)
    print("weekly snapshot", key, len(snap))

# ───────── 종목 업종(한국어): 이름 옆에 "생명공학", "반도체" 처럼 ─────────
YH_SECTORS = ["Basic Materials", "Communication Services", "Consumer Cyclical", "Consumer Defensive", "Energy",
              "Financial Services", "Healthcare", "Industrials", "Real Estate", "Technology", "Utilities"]
IND_KO = {
    # Yahoo 업종
    "Biotechnology": "생명공학", "Drug Manufacturers - General": "제약", "Drug Manufacturers - Specialty & Generic": "제약 (특수·복제약)",
    "Medical Devices": "의료기기", "Medical Instruments & Supplies": "의료 장비·소모품", "Diagnostics & Research": "진단·연구",
    "Health Information Services": "헬스케어 IT", "Healthcare Plans": "건강보험", "Medical Care Facilities": "병원·의료시설",
    "Medical Distribution": "의약품 유통", "Pharmaceutical Retailers": "약국",
    "Semiconductors": "반도체", "Semiconductor Equipment & Materials": "반도체 장비·소재", "Software - Application": "소프트웨어 (앱)",
    "Software - Infrastructure": "소프트웨어 (인프라)", "Information Technology Services": "IT 서비스", "Computer Hardware": "컴퓨터 하드웨어",
    "Communication Equipment": "통신 장비", "Electronic Components": "전자 부품", "Scientific & Technical Instruments": "계측·과학 장비",
    "Consumer Electronics": "가전·전자제품", "Solar": "태양광", "Electronics & Computer Distribution": "전자제품 유통",
    "Internet Content & Information": "인터넷 서비스", "Telecom Services": "통신 서비스", "Entertainment": "엔터테인먼트",
    "Electronic Gaming & Multimedia": "게임", "Advertising Agencies": "광고", "Broadcasting": "방송", "Publishing": "출판",
    "Aerospace & Defense": "항공우주·방산", "Airlines": "항공사", "Railroads": "철도", "Trucking": "트럭 운송",
    "Integrated Freight & Logistics": "물류", "Marine Shipping": "해운", "Conglomerates": "복합기업",
    "Specialty Industrial Machinery": "산업 기계", "Farm & Heavy Construction Machinery": "농기계·중장비",
    "Engineering & Construction": "건설·엔지니어링", "Electrical Equipment & Parts": "전기 장비", "Building Products & Equipment": "건축 자재",
    "Industrial Distribution": "산업재 유통", "Rental & Leasing Services": "렌탈·리스", "Security & Protection Services": "보안 서비스",
    "Specialty Business Services": "비즈니스 서비스", "Staffing & Employment Services": "인력 서비스", "Waste Management": "폐기물 처리",
    "Tools & Accessories": "공구", "Metal Fabrication": "금속 가공", "Pollution & Treatment Controls": "환경 설비", "Consulting Services": "컨설팅",
    "Auto Manufacturers": "자동차", "Auto Parts": "자동차 부품", "Auto & Truck Dealerships": "자동차 판매", "Recreational Vehicles": "레저 차량",
    "Internet Retail": "온라인 쇼핑", "Specialty Retail": "전문 소매", "Apparel Retail": "의류 소매", "Home Improvement Retail": "주택 용품 소매",
    "Department Stores": "백화점", "Discount Stores": "할인점", "Grocery Stores": "식료품점", "Restaurants": "외식", "Lodging": "호텔",
    "Resorts & Casinos": "리조트·카지노", "Travel Services": "여행", "Gambling": "도박·베팅", "Leisure": "레저",
    "Apparel Manufacturing": "의류", "Footwear & Accessories": "신발·잡화", "Luxury Goods": "명품", "Furnishings, Fixtures & Appliances": "가구·가전",
    "Residential Construction": "주택 건설", "Packaging & Containers": "포장재", "Personal Services": "생활 서비스",
    "Packaged Foods": "가공식품", "Beverages - Non-Alcoholic": "음료", "Beverages - Brewers": "맥주", "Beverages - Wineries & Distilleries": "주류",
    "Confectioners": "제과", "Farm Products": "농산물", "Household & Personal Products": "생활용품·화장품", "Tobacco": "담배",
    "Food Distribution": "식품 유통", "Education & Training Services": "교육",
    "Oil & Gas Integrated": "석유 (종합)", "Oil & Gas E&P": "석유·가스 개발", "Oil & Gas Midstream": "석유·가스 운송",
    "Oil & Gas Refining & Marketing": "정유", "Oil & Gas Equipment & Services": "유전 장비·서비스", "Oil & Gas Drilling": "시추",
    "Uranium": "우라늄", "Thermal Coal": "석탄",
    "Utilities - Regulated Electric": "전력", "Utilities - Renewable": "재생에너지 발전", "Utilities - Independent Power Producers": "발전 (민자)",
    "Utilities - Diversified": "유틸리티", "Utilities - Regulated Gas": "가스", "Utilities - Regulated Water": "수도",
    "Banks - Diversified": "대형 은행", "Banks - Regional": "지방 은행", "Capital Markets": "증권·투자은행", "Asset Management": "자산운용",
    "Credit Services": "카드·결제·대출", "Financial Data & Stock Exchanges": "금융 데이터·거래소", "Insurance - Life": "생명보험",
    "Insurance - Property & Casualty": "손해보험", "Insurance - Diversified": "보험", "Insurance - Reinsurance": "재보험",
    "Insurance Brokers": "보험 중개", "Insurance - Specialty": "특수 보험", "Mortgage Finance": "주택 금융", "Financial Conglomerates": "금융 복합",
    "Shell Companies": "스팩", "Specialty Chemicals": "특수 화학", "Chemicals": "화학", "Agricultural Inputs": "비료·농자재", "Steel": "철강",
    "Aluminum": "알루미늄", "Copper": "구리", "Gold": "금광", "Silver": "은광", "Other Precious Metals & Mining": "귀금속 광산",
    "Other Industrial Metals & Mining": "광산", "Building Materials": "건자재", "Lumber & Wood Production": "목재", "Paper & Paper Products": "제지",
    "REIT - Specialty": "리츠 (특수)", "REIT - Retail": "리츠 (상가)", "REIT - Office": "리츠 (오피스)", "REIT - Residential": "리츠 (주거)",
    "REIT - Industrial": "리츠 (물류)", "REIT - Healthcare Facilities": "리츠 (의료)", "REIT - Diversified": "리츠", "REIT - Hotel & Motel": "리츠 (호텔)",
    "Real Estate Services": "부동산 서비스", "Real Estate - Development": "부동산 개발",
    # S&P 500(GICS) 세부 업종
    "Health Care Equipment": "의료기기", "Pharmaceuticals": "제약", "Life Sciences Tools & Services": "바이오 장비·서비스",
    "Health Care Services": "헬스케어 서비스", "Managed Health Care": "건강보험", "Health Care Distributors": "의약품 유통",
    "Health Care Facilities": "병원", "Health Care Supplies": "의료 소모품", "Application Software": "소프트웨어 (앱)",
    "Systems Software": "소프트웨어 (시스템)", "Semiconductor Materials & Equipment": "반도체 장비·소재",
    "Technology Hardware, Storage & Peripherals": "컴퓨터 하드웨어", "Electronic Equipment & Instruments": "전자 장비",
    "IT Consulting & Other Services": "IT 서비스", "Internet Services & Infrastructure": "인터넷 인프라",
    "Interactive Media & Services": "인터넷 서비스", "Movies & Entertainment": "영화·엔터테인먼트", "Interactive Home Entertainment": "게임",
    "Integrated Telecommunication Services": "통신 서비스", "Wireless Telecommunication Services": "무선 통신", "Cable & Satellite": "케이블·위성",
    "Industrial Conglomerates": "복합기업", "Building Products": "건축 자재", "Industrial Machinery & Supplies & Components": "산업 기계",
    "Construction Machinery & Heavy Transportation Equipment": "중장비", "Electrical Components & Equipment": "전기 장비",
    "Heavy Electrical Equipment": "중전기기", "Construction & Engineering": "건설·엔지니어링", "Air Freight & Logistics": "항공 물류",
    "Passenger Airlines": "항공사", "Rail Transportation": "철도", "Cargo Ground Transportation": "육상 운송",
    "Passenger Ground Transportation": "승차 공유", "Environmental & Facilities Services": "환경 서비스", "Human Resource & Employment Services": "인력 서비스",
    "Research & Consulting Services": "리서치·컨설팅", "Data Processing & Outsourced Services": "데이터 처리", "Trading Companies & Distributors": "산업재 유통",
    "Diversified Support Services": "비즈니스 서비스", "Agricultural & Farm Machinery": "농기계",
    "Automobile Manufacturers": "자동차", "Automotive Parts & Equipment": "자동차 부품", "Automotive Retail": "자동차 판매",
    "Broadline Retail": "온라인·종합 쇼핑", "Hotels, Resorts & Cruise Lines": "호텔·크루즈", "Casinos & Gaming": "카지노",
    "Apparel, Accessories & Luxury Goods": "의류·명품", "Apparel Retail": "의류 소매", "Home Improvement Retail": "주택 용품 소매",
    "Other Specialty Retail": "전문 소매", "Computer & Electronics Retail": "전자제품 소매", "Homebuilding": "주택 건설",
    "Household Appliances": "가전", "Home Furnishings": "가구", "Leisure Products": "레저용품", "Distributors": "유통",
    "Consumer Staples Merchandise Retail": "할인점", "Food Retail": "식료품점", "Drug Retail": "약국", "Packaged Foods & Meats": "가공식품",
    "Soft Drinks & Non-alcoholic Beverages": "음료", "Brewers": "맥주", "Distillers & Vintners": "주류", "Household Products": "생활용품",
    "Personal Care Products": "화장품·개인용품", "Agricultural Products & Services": "농산물", "Food Distributors": "식품 유통",
    "Integrated Oil & Gas": "석유 (종합)", "Oil & Gas Exploration & Production": "석유·가스 개발", "Oil & Gas Storage & Transportation": "석유·가스 운송",
    "Oil & Gas Equipment & Services": "유전 장비·서비스", "Electric Utilities": "전력", "Multi-Utilities": "유틸리티", "Gas Utilities": "가스",
    "Water Utilities": "수도", "Independent Power Producers & Energy Traders": "발전 (민자)", "Renewable Electricity": "재생에너지 발전",
    "Diversified Banks": "대형 은행", "Regional Banks": "지방 은행", "Investment Banking & Brokerage": "증권·투자은행",
    "Asset Management & Custody Banks": "자산운용", "Consumer Finance": "카드·대출", "Transaction & Payment Processing Services": "결제",
    "Financial Exchanges & Data": "금융 데이터·거래소", "Life & Health Insurance": "생명보험", "Property & Casualty Insurance": "손해보험",
    "Multi-line Insurance": "보험", "Reinsurance": "재보험", "Multi-Sector Holdings": "지주회사", "Fertilizers & Agricultural Chemicals": "비료",
    "Commodity Chemicals": "범용 화학", "Diversified Chemicals": "화학", "Industrial Gases": "산업용 가스", "Metal, Glass & Plastic Containers": "포장재",
    "Paper & Plastic Packaging Products & Materials": "포장재", "Construction Materials": "건자재", "Data Center REITs": "리츠 (데이터센터)",
    "Telecom Tower REITs": "리츠 (통신탑)", "Industrial REITs": "리츠 (물류)", "Retail REITs": "리츠 (상가)", "Multi-Family Residential REITs": "리츠 (주거)",
    "Single-Family Residential REITs": "리츠 (주택)", "Health Care REITs": "리츠 (의료)", "Office REITs": "리츠 (오피스)", "Self-Storage REITs": "리츠 (창고)",
    "Hotel & Resort REITs": "리츠 (호텔)", "Timber REITs": "리츠 (산림)", "Other Specialized REITs": "리츠 (특수)", "Real Estate Services": "부동산 서비스",
    "Restaurants": "외식", "Education Services": "교육", "Advertising": "광고", "Broadcasting": "방송", "Publishing": "출판",
    "Electronic Components": "전자 부품", "Electronic Manufacturing Services": "전자제품 위탁생산", "Technology Distributors": "전자제품 유통",
    "Communications Equipment": "통신 장비", "Semiconductors": "반도체", "Steel": "철강", "Copper": "구리", "Gold": "금광", "Tobacco": "담배",
    "Footwear": "신발", "Specialty Chemicals": "특수 화학", "Aerospace & Defense": "항공우주·방산", "Insurance Brokers": "보험 중개",
}
# Yahoo 분류가 너무 넓은 테마 종목은 직접 지정 (예: 양자컴퓨터 회사가 '컴퓨터 하드웨어'로 나옴)
IND_OVERRIDE = {**{t: "양자컴퓨팅" for t in ["IONQ", "QUBT", "RGTI", "QBTS", "ARQQ", "QMCO", "LAES", "XNDU"]},
                "ASTS": "위성통신", "RKLB": "우주 발사체", "LUNR": "우주 탐사", "RDW": "우주 인프라", "PL": "위성 데이터", "SPCE": "우주 관광",
                "005930.KS": "반도체·전자", "PLTR": "AI 데이터 분석", "OKLO": "원자력 (소형원전)", "SMR": "원자력 (소형원전)", "NNE": "원자력 (소형원전)"}
IND_FIX = {"우주항공과국방": "항공우주·방산"}
IND_CACHE = path("ind_ko_cache.json")

def ind_ko(en, cache):
    en = (en or "").strip()
    if not en: return ""
    if en in IND_KO: return IND_KO[en]
    if en not in cache:
        cache[en] = (ko_translate(en) or en).strip()
    return cache[en]

def yahoo_ind(joined):
    """metrics._ind = '섹터 업종' → 업종만"""
    for s0 in YH_SECTORS:
        if joined.startswith(s0 + " "): return joined[len(s0) + 1:]
    return joined

def naver_ind(sym):
    """한국 종목: 네이버 업종 이름 (Yahoo에 업종이 없을 때)"""
    code = sym.split(".")[0]
    try:
        j = S.get(f"https://m.stock.naver.com/api/stock/{code}/integration", timeout=15).json()
        ic = j.get("industryCode") or (j.get("stockItem") or {}).get("industryCode")
        if not ic: return ""
        g = S.get(f"https://m.stock.naver.com/api/stocks/industry/{ic}", params={"page": 1, "pageSize": 1}, timeout=15).json()
        return ((g.get("groupInfo") or {}).get("name") or "").strip()
    except Exception as e: print("naver ind fail", sym, e); return ""

def do_ind(stocks):
    """ind.json = {종목: 한국어 업종} — 내 목록·S&P 500 전부. 업종은 잘 안 바뀌니 기존 값 재사용"""
    old = load(path("ind.json"), {}) or {}
    cache = load(IND_CACHE, {}) or {}
    metrics = load(path("metrics.json"), {}) or {}
    sp = load(path("sp500.json"), {}) or {}
    out = {}
    for m in sp.get("m", []):
        if len(m) > 3 and m[3]: out[m[0]] = ind_ko(m[3], cache)
    for sym, st in stocks.items():
        if st.get("etf"): continue
        en = yahoo_ind((metrics.get(sym) or {}).get("_ind", ""))
        if en: out[sym] = ind_ko(en, cache)
        elif old.get(sym): out[sym] = old[sym]
        elif is_kr(sym):
            k = naver_ind(sym)
            if k: out[sym] = k
    for sym, v in old.items(): out.setdefault(sym, v)
    out = {k: IND_FIX.get(v, v) for k, v in out.items()}
    out.update({k: v for k, v in IND_OVERRIDE.items() if k in out or k in stocks})
    save(IND_CACHE, cache); save(path("ind.json"), out)
    miss = [s for s, st in stocks.items() if not st.get("etf") and s not in out]
    print("ind", len(out), "missing", len(miss), miss[:15])
    return out

# ───────── 추천: '좋은 회사가 크게 빠진' 종목 (예: 2022년 엔비디아) ─────────
# 신호(초록)가 많이 켜졌는데 + 회사 자체는 튼튼한 것: 매출이 크고 빠르게 늘고, 이익을 내고, 마진이 높고, 덩치가 큰 회사
# '제2의 엔비디아·팔란티어'를 찾는 거라 앞으로 커질 산업만 (석유·담배·카지노·은행·리츠 같은 성숙/사양 산업은 제외)
FUTURE_IND = {"반도체", "반도체 장비·소재", "반도체·전자", "소프트웨어 (앱)", "소프트웨어 (인프라)", "소프트웨어 (시스템)", "인터넷 서비스", "인터넷 인프라",
              "컴퓨터 하드웨어", "통신 장비", "전자 부품", "전자 장비", "계측·과학 장비", "데이터 처리", "IT 서비스", "결제", "금융 데이터·거래소", "게임",
              "항공우주·방산", "생명공학", "바이오 장비·서비스", "의료기기", "진단·연구", "헬스케어 IT", "전기 장비", "중전기기",
              "재생에너지 발전", "발전 (민자)", "우라늄", "태양광", "양자컴퓨팅", "위성통신", "우주 발사체", "우주 탐사", "우주 인프라", "위성 데이터",
              "원자력 (소형원전)", "AI 데이터 분석", "리츠 (데이터센터)", "온라인 쇼핑", "온라인·종합 쇼핑", "전자제품 위탁생산", "산업 기계"}

# 산업마다 원래 마진 구조가 달라서(소프트웨어 80% vs 전력장비 30%) 매출총이익률 기준을 산업별로 따로 둠
GM_BAR = {**{k: 0.55 for k in ["소프트웨어 (앱)", "소프트웨어 (인프라)", "소프트웨어 (시스템)", "인터넷 서비스", "AI 데이터 분석", "게임", "금융 데이터·거래소", "결제", "헬스케어 IT", "데이터 처리"]},
          **{k: 0.40 for k in ["반도체", "반도체 장비·소재", "반도체·전자", "생명공학", "바이오 장비·서비스", "의료기기", "진단·연구", "인터넷 인프라", "통신 장비", "계측·과학 장비"]}}
GM_DEFAULT = 0.20   # 하드웨어·전력 장비·방산·우주·원전·에너지 등 '물건 만드는' 산업
def gm_bar(ind): return GM_BAR.get(ind, GM_DEFAULT)

def pick_score(r, m, ind=""):
    g = sum(1 for x in r["s"] if x[2] == 2)
    rg, gm, om, fcf = m.get("rg"), m.get("gm"), m.get("om"), m.get("fcf")
    cap, fpe, peg, de = m.get("capUsd") or 0, m.get("fpe"), m.get("peg"), m.get("de")
    why, fails = [], []
    if ind not in FUTURE_IND: fails.append("미래 산업 아님")
    if g < 3: fails.append("초록 3개 미만")
    if cap < 5e9: fails.append("시총 $50억 미만")
    if rg is None or rg < 0.15: fails.append("매출 성장 15% 미만")
    if gm is None or gm < gm_bar(ind): fails.append(f"매출총이익률 {gm_bar(ind) * 100:.0f}% 미만")
    if not ((om or 0) > 0 or (fcf or 0) > 0): fails.append("적자")
    if de is not None and de > 250: fails.append("부채 과다")
    # 점수: 성장 속도를 가장 크게, 그다음 수익성·싼 정도·신호
    score = g * 6 + min(rg or 0, 1.5) * 40 + (gm or 0) * 15 + max(min(om or 0, 0.5), 0) * 20 \
            + (6 if fpe and 0 < fpe < 35 else 0) + (6 if peg and 0 < peg < 1.5 else 0) + min(cap / 1e11, 5)
    if ind: why.append(ind)
    why.append(f"🟢{g}")
    if rg is not None: why.append(f"매출 {'+' if rg >= 0 else ''}{rg * 100:.0f}%")
    if om is not None: why.append(f"영업이익률 {om * 100:.0f}%" if om > 0 else "영업적자")
    if (om is None or om <= 0) and fcf and fcf > 0:   # 장부상 적자지만 실제 현금은 벌고 있음 (주식보상 비용 등 현금이 안 나가는 비용 때문)
        why.append(f"현금흐름 흑자 ${fcf / 1e9:.1f}B" if fcf >= 1e9 else f"현금흐름 흑자 ${fcf / 1e6:,.0f}M")
    if gm is not None: why.append(f"매출총이익률 {gm * 100:.0f}%")
    if fpe and fpe > 0: why.append(f"선행 PER {fpe:.0f}")
    if cap: why.append(f"시총 ${cap / 1e9:,.0f}B" if cap < 1e12 else f"시총 ${cap / 1e12:.1f}T")
    return round(score, 1), why, fails

def do_picks(rows):
    IND = load(path("ind.json"), {}) or {}
    metrics = load(path("metrics.json"), {}) or {}
    fund = load(path("fund.json"), {}) or {}
    # S&P 500 중 내 목록 밖 종목: 초록 3개 이상인 것만 재무를 받아 둠 (일주일에 1번)
    need = [s for s, r in rows.items() if s not in metrics and not r.get("etf") and sum(1 for x in r["s"] if x[2] == 2) >= 3
            and (NOW - (fund.get(s) or {}).get("at", 0)) > 7 * 86400]
    def get(sym):
        try:
            sm = summary(sym, False, 1, rows[sym].get("p") or 0)
            if sm: fund[sym] = {"at": NOW, "raw": sm["raw"]}
        except Exception as e: print("fund fail", sym, e)
    with ThreadPoolExecutor(4) as ex: list(ex.map(get, need[:80]))
    save(path("fund.json"), fund)
    picks, near = [], []
    for sym, r in rows.items():
        if r.get("etf") or sym.startswith("^"): continue
        m = metrics.get(sym) or (fund.get(sym) or {}).get("raw")
        if not m: continue
        sc, why, fails = pick_score(r, m, IND.get(sym, ""))
        item = {"t": sym, "score": sc, "why": why, "fail": fails}
        (picks if not fails else near).append(item)
    picks.sort(key=lambda x: -x["score"])
    near = sorted([x for x in near if len(x["fail"]) == 1 and "미래 산업 아님" not in x["fail"]], key=lambda x: -x["score"])
    print("picks", [(x["t"], x["score"]) for x in picks[:8]], "near", [(x["t"], x["fail"]) for x in near[:5]])
    return {"top": picks[:8], "near": near[:5]}

# ───────── 추천 기록: 매주 '지금 눈여겨볼 종목'과 그때 지표·이유를 영구 저장 ─────────
PICK_DIR = "history/picks"
def pick_snapshot(picks, rows):
    if not picks or not (picks.get("top") or picks.get("near")): return
    kst = time.gmtime(NOW + 9 * 3600)
    y, w, _ = __import__("datetime").date(kst.tm_year, kst.tm_mon, kst.tm_mday).isocalendar()
    key = f"{y}-W{w:02d}"
    os.makedirs(PICK_DIR, exist_ok=True)
    idx = load(os.path.join(PICK_DIR, "index.json"), []) or []
    if any(x["week"] == key for x in idx): return
    def one(x): r = rows.get(x["t"]) or {}; return {**x, "p": r.get("p"), "n": r.get("n", ""), "s": r.get("s", [])}
    snap = {"week": key, "date": time.strftime("%Y-%m-%d", kst), "at": int(NOW * 1000),
            "sp": (rows.get("^GSPC") or {}).get("p"), "top": [one(x) for x in picks.get("top", [])[:8]], "near": [one(x) for x in picks.get("near", [])[:5]]}
    save(os.path.join(PICK_DIR, key + ".json"), snap)
    idx.insert(0, {"week": key, "date": snap["date"], "count": len(snap["top"])}); save(os.path.join(PICK_DIR, "index.json"), idx)
    print("pick snapshot", key, [x["t"] for x in snap["top"]])

# ───────── 5년 전에 이 앱을 썼다면? — 같은 기준을 과거 날짜마다 그때 알 수 있던 데이터로만 다시 돌려 봄 ─────────
# 가격 신호: 그 날짜까지의 일봉·주봉만 사용 / 재무: 회계연도 끝 + 75일(발표 시차)이 지난 연간 실적만 사용 → 미래 정보 안 씀
BT_DIR = path("bt")
BT_TYPES = "annualTotalRevenue,annualGrossProfit,annualOperatingIncome,annualFreeCashFlow,annualDilutedAverageShares"

def bt_fund(sym):
    r = get(f"https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{urllib.parse.quote(sym)}"
            f"?symbol={urllib.parse.quote(sym)}&type={BT_TYPES}&period1=1262304000&period2={int(NOW)}")
    if not r or r.status_code != 200: return None
    out = {}
    for res in (r.json().get("timeseries") or {}).get("result") or []:
        ty = ((res.get("meta") or {}).get("type") or [""])[0]
        for v in res.get(ty) or []:
            if not v or not v.get("asOfDate"): continue
            d = int(time.mktime(time.strptime(v["asOfDate"], "%Y-%m-%d")))
            out.setdefault(str(d), {})[ty.replace("annual", "")] = (v.get("reportedValue") or {}).get("raw")
    return out

# Yahoo 연간 실적은 최근 4년치뿐이라, 미국 종목은 SEC(미국 증권거래위원회) 공시 데이터로 그 이전 해를 채움 (무료·10년 이상)
# SEC는 요청자 연락처(이메일)를 User-Agent에 적어야 받아 줌 → GitHub 비밀값 SEC_EMAIL 에서 읽음 (없으면 SEC는 건너뜀)
SEC_EMAIL = os.environ.get("SEC_EMAIL", "").strip()
SEC_UA = {"User-Agent": f"StockRadar/1.0 ({SEC_EMAIL})", "Accept-Encoding": "gzip, deflate"}
SEC_TAGS = {"TotalRevenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax"],
            "GrossProfit": ["GrossProfit"], "OperatingIncome": ["OperatingIncomeLoss"],
            "_ocf": ["NetCashProvidedByUsedInOperatingActivities"], "_capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
            "DilutedAverageShares": ["WeightedAverageNumberOfDilutedSharesOutstanding"]}
SEC_CIK = None
def sec_load_cik():
    global SEC_CIK
    if SEC_CIK is not None: return
    SEC_CIK = {}
    if not SEC_EMAIL: print("sec skipped (no SEC_EMAIL)"); return
    for u in ["https://www.sec.gov/files/company_tickers.json", "https://www.sec.gov/include/ticker.txt"]:
        try:
            r = requests.get(u, headers=SEC_UA, timeout=30)
            print("sec cik", u, r.status_code, len(r.text), r.text[:120].replace("\n", " ") if r.status_code != 200 else "")
            if r.status_code != 200: continue
            if u.endswith(".json"): SEC_CIK = {v["ticker"]: v["cik_str"] for v in r.json().values()}
            else: SEC_CIK = {a.upper(): int(b) for a, b in (l.split("\t") for l in r.text.splitlines() if "\t" in l)}
            if SEC_CIK: return
        except Exception as e: print("sec cik fail", u, e)

def sec_fund(sym):
    if SEC_CIK is None: sec_load_cik()
    cik = SEC_CIK.get(sym.replace("-", "."), SEC_CIK.get(sym))
    if not cik: return {}
    r = requests.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json", headers=SEC_UA, timeout=30)
    if r.status_code != 200: print("sec facts", sym, r.status_code); return {}
    facts = (r.json().get("facts") or {}).get("us-gaap") or {}
    out = {}
    for key, tags in SEC_TAGS.items():
        got = {}
        for tag in tags:
            for unit, items in ((facts.get(tag) or {}).get("units") or {}).items():
                for it in items:
                    if it.get("form") not in ("10-K", "10-K/A") or not it.get("start") or not it.get("end"): continue
                    st, en = (int(time.mktime(time.strptime(it[x], "%Y-%m-%d"))) for x in ("start", "end"))
                    if not 330 * 86400 <= en - st <= 400 * 86400: continue
                    got.setdefault(en, it["val"])          # 같은 해는 앞 태그·처음 나온 값 우선
            # 회사마다 해마다 쓰는 태그가 바뀌어서(예: 2018년 회계기준 변경) 모든 태그를 합침
        for en, v in got.items(): out.setdefault(str(en), {})[key] = v
    for k, v in out.items():
        if v.get("_ocf") is not None and v.get("_capex") is not None: v["FreeCashFlow"] = v["_ocf"] - v["_capex"]
        v.pop("_ocf", None); v.pop("_capex", None)
    return out

def bt_fetch(universe):
    """종목마다 10년 일봉 + 연간 실적을 한 번 받아 bt/ 에 저장 (한 번에 최대 120종목씩, 한 달 지나면 새로)"""
    os.makedirs(BT_DIR, exist_ok=True)
    sec_load_cik()
    def need(s):
        f = os.path.join(BT_DIR, fname(s) + ".json")
        if stale("bt4:" + s, 30 * 86400) or not os.path.exists(f): return True
        return bool(SEC_CIK) and not is_kr(s) and not s.startswith("^") and not (load(f) or {}).get("sec")   # SEC 이메일을 나중에 넣으면 예전 해 채우러 다시
    todo = [s for s in universe if need(s)][:120]
    def one(sym):
        try:
            c = chart(sym, "10y", "1d"); f = bt_fund(sym) or {}
            if not is_kr(sym):
                try:
                    yh_first = min((int(k) for k in f), default=10**12)
                    for k, v in sec_fund(sym).items():
                        if int(k) < yh_first - 200 * 86400: f[k] = v   # Yahoo에 없는 예전 해만 SEC로
                except Exception as e: print("sec fail", sym, e)
            if c: save(os.path.join(BT_DIR, fname(sym) + ".json"), {"t": c["t"], "c": c["c"], "f": f or {}, "sec": bool(SEC_CIK)}); mark("bt4:" + sym)
        except Exception as e: print("bt fetch fail", sym, e)
    with ThreadPoolExecutor(4) as ex: list(ex.map(one, todo))
    have = sum(1 for s in universe if not stale("bt4:" + s, 30 * 86400))
    print("bt fetch", len(todo), "have", have, "/", len(universe))
    return have

def bt_price(t, c, at):
    i = bisect.bisect_right(t, at) - 1
    return c[i] if i >= 0 else None

def bt_fund_at(f, at, rate):
    yrs = sorted(int(k) for k, v in f.items() if int(k) + 75 * 86400 <= at and v.get("TotalRevenue"))
    if not yrs or yrs[-1] < at - 500 * 86400: return None   # 1년 넘게 지난 실적만 있으면 그때 자료가 빠진 것 → 안 씀
    cur = f[str(yrs[-1])]; prev = f[str(yrs[-2])] if len(yrs) > 1 else {}
    rev = cur.get("TotalRevenue"); m = {}
    if prev.get("TotalRevenue"): m["rg"] = rev / prev["TotalRevenue"] - 1
    if cur.get("GrossProfit") is not None: m["gm"] = cur["GrossProfit"] / rev
    if cur.get("OperatingIncome") is not None: m["om"] = cur["OperatingIncome"] / rev
    if cur.get("FreeCashFlow") is not None: m["fcf"] = cur["FreeCashFlow"]
    m["_sh"] = cur.get("DilutedAverageShares"); m["_rate"] = rate
    return m

def do_backtest(universe, rate):
    """매주 금요일마다(최대 9년 전부터) '그때 이 앱이 뽑았을 종목'을 계산 → 앱에서 원하는 날짜를 골라 볼 수 있게.
    연도별 파일(bt/YYYY.json)로 나눠 저장해서 폰은 고른 해만 받음."""
    have = bt_fetch(universe)
    if have < len(universe) * 0.8: print("bt waiting for data"); return
    idx_p = path("btw", "index.json")
    old = load(idx_p, {}) or {}
    if old.get("at") and NOW - old["at"] / 1000 < 6 * 86400 and old.get("n") == have and old.get("v") == 7: return   # 일주일에 한 번만
    IND = load(path("ind.json"), {}) or {}
    data = {}
    for s in universe:
        d = load(os.path.join(BT_DIR, fname(s) + ".json"))
        if d and d.get("t"): data[s] = d
    spx = data.get("^GSPC") or {}
    st, sc_ = spx.get("t", []), spx.get("c", [])
    H = {"r1m": 30, "r3m": 91, "r6m": 182, "r1y": 365}
    def fwd(t, c, at, p0):
        out = {}
        for k, dd in H.items():
            if at + dd * 86400 < NOW:
                p1 = bt_price(t, c, at + dd * 86400)
                if p1 and p0: out[k] = round((p1 / p0 - 1) * 100, 2)
        if c and p0: out["rNow"] = round((c[-1] / p0 - 1) * 100, 2)
        return out
    # 매주 금요일 (UTC 기준), 최근 → 9년 전
    last_fri = NOW - ((time.gmtime(NOW).tm_wday - 4) % 7) * 86400
    dates = [int(last_fri - k * 7 * 86400) // 86400 * 86400 + 20 * 3600 for k in range(0, 52 * 9)]
    weeks = []
    for at in dates:
        cands, cov = [], 0
        for s, d in data.items():
            if s.startswith("^"): continue
            t, c = d["t"], d["c"]
            i = bisect.bisect_right(t, at)
            if i < 260: continue
            m = bt_fund_at(d.get("f") or {}, at, rate if is_kr(s) else 1)
            if not m: continue
            cov += 1
            px = c[i - 1]
            if m.get("_sh"): m["capUsd"] = px * m["_sh"] / m["_rate"]
            # 회사 조건부터 (빠름) → 통과한 종목만 가격 신호 계산
            if IND.get(s, "") not in FUTURE_IND or (m.get("capUsd") or 0) < 5e9 or (m.get("rg") or -1) < 0.15 or (m.get("gm") or 0) < gm_bar(IND.get(s, "")) or not ((m.get("om") or 0) > 0 or (m.get("fcf") or 0) > 0): continue
            daily = c[bisect.bisect_left(t, at - 366 * 86400):i]
            wk = c[bisect.bisect_left(t, at - 5 * 365.25 * 86400):i][::-1][::5][::-1]
            sig = price_signals(daily, wk, px, False, s)
            if sum(1 for x in sig if x[2] == 2) < 3: continue
            score, why, fails = pick_score({"s": sig}, m, IND.get(s, ""))
            if fails: continue
            cands.append({"t": s, "score": score, "why": why, "s": sig, "p": px, **fwd(t, c, at, px)})
        if cov < 30: continue
        cands.sort(key=lambda x: -x["score"])
        sp0 = bt_price(st, sc_, at)
        weeks.append({"d": time.strftime("%Y-%m-%d", time.gmtime(at)), "cov": cov, "n": len(cands), "top": cands[:20], "sp": fwd(st, sc_, at, sp0)})   # 통과한 종목 전부(최대 20)
    def avg(l): l = [x for x in l if x is not None]; return round(sum(l) / len(l), 2) if l else None
    for w in weeks:
        for k in list(H) + ["rNow"]: w["avg_" + k] = avg([x.get(k) for x in w["top"]])
    os.makedirs(path("btw"), exist_ok=True)
    years = sorted({w["d"][:4] for w in weeks})
    for y in years: save(path("btw", y + ".json"), [w for w in weeks if w["d"].startswith(y)])
    done = [w for w in weeks if w["top"] and w.get("avg_r1y") is not None and w["sp"].get("r1y") is not None]
    summ = {"weeks": len(done), "avg1y": avg([w["avg_r1y"] for w in done]), "sp1y": avg([w["sp"]["r1y"] for w in done]),
            "beat": sum(1 for w in done if w["avg_r1y"] > w["sp"]["r1y"]), "empty": sum(1 for w in weeks if not w["top"])}
    save(idx_p, {"at": int(NOW * 1000), "n": have, "v": 7, "first": weeks[-1]["d"] if weeks else None, "last": weeks[0]["d"] if weeks else None,
                 "years": years, "summary": summ})
    print("backtest", len(weeks), "weeks", weeks[-1]["d"] if weeks else "", summ)

# ───────── 수급: 누가 사고 있나 ─────────
# 한국 종목: 네이버 '투자자별 매매동향'(개인·외국인·기관 하루 순매수, 외국인 보유율)
# 미국 종목: 개인·외국인 구분 자료가 없어서 대신 기관 보유율·상위 기관 증감·내부자(임원) 매매 → 매일 비율을 쌓아 '과거 비율' 추이로
FLOW_DIR = path("flow")
def numk(v):
    if v is None: return None
    if isinstance(v, (int, float)): return v
    t = str(v).replace(",", "").replace("+", "").replace("%", "").strip()
    try: return float(t)
    except Exception: return None

def flow_kr(sym, old_rows=None):
    """하루 단위 순매수. 처음엔 여러 페이지(약 1년)를 받고, 그 뒤엔 최근 것만 받아 저장된 기록에 이어 붙임"""
    code = sym.split(".")[0]
    items = []
    for pg in range(1, 2):
        r = S.get(f"https://m.stock.naver.com/api/stock/{code}/trend", params={"pageSize": 60, "page": pg}, timeout=15)
        if r.status_code != 200: print("flow kr", sym, pg, r.status_code); break
        j = r.json()
        got = j if isinstance(j, list) else (j.get("trends") or j.get("items") or j.get("result") or [])
        if not got: break
        before = len({str(x.get("bizdate")) for x in items})
        items += got
        if len({str(x.get("bizdate")) for x in items}) == before: break   # 페이지 기능이 없으면 같은 게 와서 멈춤
    if items and not getattr(flow_kr, "_logged", False): print("flow kr keys", list(items[0].keys())); flow_kr._logged = True
    rows = []
    for it in items:
        d = str(it.get("bizdate") or it.get("localTradedAt") or it.get("date") or "")[:10].replace(".", "-")
        if len(d) == 8 and d.isdigit(): d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        rows.append({"d": d, "ind": numk(it.get("individualPureBuyQuant")), "frn": numk(it.get("foreignerPureBuyQuant")),
                     "org": numk(it.get("organPureBuyQuant")), "close": numk(it.get("closePrice")), "frnRatio": numk(it.get("foreignerHoldRatio"))})
    byd = {x["d"]: x for x in (old_rows or [])}
    # 네이버는 최근 60거래일만 줘서, 받은 날들을 계속 이어 붙여 기록을 늘려 감 (최대 약 3년)
    for x in rows:
        if x["d"]: byd[x["d"]] = x
    rows = sorted(byd.values(), key=lambda x: x["d"], reverse=True)
    return {"rows": rows[:800]}   # 약 3년치까지 쌓아 둠

def flow_us(sym):
    r = get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(sym)}?modules=majorHoldersBreakdown,institutionOwnership,netSharePurchaseActivity,insiderTransactions,defaultKeyStatistics" + cq())
    if not r or r.status_code != 200: return None
    try: res = r.json()["quoteSummary"]["result"][0]
    except Exception: return None
    mh, io, ns, it = (res.get(k) or {} for k in ("majorHoldersBreakdown", "institutionOwnership", "netSharePurchaseActivity", "insiderTransactions"))
    so = raw(res.get("defaultKeyStatistics") or {}, "sharesOutstanding")
    top = []
    for o in (io.get("ownershipList") or [])[:10]:
        top.append({"n": o.get("organization"), "pct": raw(o, "pctHeld"), "chg": raw(o, "pctChange"), "d": (o.get("reportDate") or {}).get("fmt")})
    tx = []
    for o in (it.get("transactions") or [])[:12]:
        tx.append({"n": o.get("filerName"), "rel": o.get("filerRelation"), "txt": o.get("transactionText") or "", "d": (o.get("startDate") or {}).get("fmt"),
                   "sh": raw(o, "shares"), "v": raw(o, "value")})
    return {"so": so, "inst": raw(mh, "institutionsPercentHeld"), "insider": raw(mh, "insidersPercentHeld"), "instCnt": raw(mh, "institutionsCount"),
            "floatInst": raw(mh, "institutionsFloatPercentHeld"), "top": top, "tx": tx,
            "ins6m": {"buy": raw(ns, "buyInfoShares"), "buyN": raw(ns, "buyInfoCount"), "sell": raw(ns, "sellInfoShares"), "sellN": raw(ns, "sellInfoCount"),
                      "net": raw(ns, "netInfoShares"), "pctHeld": raw(ns, "totalInsiderShares") and raw(ns, "netPercentInsiderShares")}}

def do_flows(stocks):
    os.makedirs(FLOW_DIR, exist_ok=True)
    todo = [s for s, st in stocks.items() if not st.get("etf") and not s.startswith("^") and stale(("fl6:" if is_kr(s) else "flu2:") + s, 12 * 3600)][:120]
    def one(sym):
        try:
            fp = os.path.join(FLOW_DIR, fname(sym) + ".json")
            old = load(fp, {}) or {}
            f = flow_kr(sym, old.get("rows")) if is_kr(sym) else flow_us(sym)
            if not f: return
            hist = old.get("hist") or []
            today = time.strftime("%Y-%m-%d", time.gmtime(NOW + 9 * 3600))
            snap = {"d": today}
            if is_kr(sym):
                fr = next((x["frnRatio"] for x in f["rows"] if x.get("frnRatio") is not None), None)
                if fr is not None: snap["frn"] = fr
            else:
                if f.get("inst") is not None: snap["inst"] = round(f["inst"] * 100, 2)
                if f.get("insider") is not None: snap["insider"] = round(f["insider"] * 100, 2)
            if len(snap) > 1:
                hist = [h for h in hist if h["d"] != today] + [snap]
            save(fp, {"at": int(NOW * 1000), "kr": is_kr(sym), **f, "hist": hist[-500:], **({"i13": old["i13"]} if old.get("i13") else {})})   # 매일 비율을 쌓아 '과거 비율' 추이
            mark(("fl6:" if is_kr(sym) else "flu2:") + sym)
        except Exception as e: print("flow fail", sym, e)
    with ThreadPoolExecutor(6) as ex: list(ex.map(one, todo))
    kr1 = next((s for s in todo if is_kr(s)), None)
    if kr1: print("flows kr rows", kr1, len((load(os.path.join(FLOW_DIR, fname(kr1) + ".json"), {}) or {}).get("rows", [])))
    print("flows", len(todo))

# ───────── 미국 기관 보유율 '과거' 추이: SEC 13F 공시 묶음(분기마다)에서 직접 계산 ─────────
# 13F = 운용자산 1억 달러 이상 기관이 분기마다 내는 보유 종목 신고. SEC가 분기 묶음 파일(zip)로 공개함.
# 종목별로 '기관이 가진 주식 수 합계'와 '보유 기관 수'를 분기마다 구해서, 주식 수(발행주식)로 나눠 기관 보유율 추이를 만듦.
I13_DIR = path("inst13f")
def i13_list():
    st = load(os.path.join(I13_DIR, "list3.json"), {}) or {}
    if st.get("at") and NOW - st["at"] < 7 * 86400: return st["zips"]
    r = requests.get("https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets", headers=SEC_UA, timeout=30)
    if r.status_code != 200:
        r = requests.get("https://www.sec.gov/dera/data/form-13f-data-sets", headers=SEC_UA, timeout=30)
    zips = list(set(re.findall(r'href="([^"]+form13f\.zip)"', r.text)))
    zips = [z if z.startswith("http") else "https://www.sec.gov" + z for z in zips]
    def zend(z):   # 파일 이름의 기간 끝 날짜로 정렬 (2023q4_… / 01dec2024-28feb2025_…)
        n = z.rsplit("/", 1)[-1]
        m = re.match(r"(\d{4})q(\d)", n)
        if m: return f"{m.group(1)}-{int(m.group(2)) * 3:02d}-28"
        m = re.search(r"-(\d{2})([a-zA-Z]{3})(\d{4})_", n)
        if m: return time.strftime("%Y-%m-%d", time.strptime(m.group(1) + m.group(2) + m.group(3), "%d%b%Y"))
        return "0"
    zips.sort(key=zend)
    print("13f names", [z.rsplit("/", 1)[-1] for z in zips[-14:]])
    print("13f list", r.status_code, len(zips), zips[-2:])
    save(os.path.join(I13_DIR, "list3.json"), {"at": NOW, "zips": zips})
    return zips

def i13_process(url):
    """zip 하나 → {기준분기: {CUSIP: [주식수, 기관수, 금액]}} (정정 신고 제외, 옵션 제외)"""
    import zipfile, csv, io, tempfile
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    with requests.get(url, headers=SEC_UA, stream=True, timeout=300) as r:
        if r.status_code != 200: print("13f dl", r.status_code, url); return None
        for ch in r.iter_content(1 << 20): tmp.write(ch)
    tmp.close()
    z = zipfile.ZipFile(tmp.name)
    names = {n.split("/")[-1].upper(): n for n in z.namelist()}
    csv.field_size_limit(10 ** 7)
    period = {}
    with z.open(names["SUBMISSION.TSV"]) as f:
        for row in csv.DictReader(io.TextIOWrapper(f, "utf-8", errors="ignore"), delimiter="\t"):
            if row.get("SUBMISSIONTYPE") == "13F-HR": period[row["ACCESSION_NUMBER"]] = row.get("PERIODOFREPORT", "")
    agg = {}
    with z.open(names["INFOTABLE.TSV"]) as f:
        for row in csv.DictReader(io.TextIOWrapper(f, "utf-8", errors="ignore"), delimiter="\t"):
            p = period.get(row.get("ACCESSION_NUMBER"))
            if not p or row.get("PUTCALL") or row.get("SSHPRNAMTTYPE") != "SH": continue
            try: sh = float(row.get("SSHPRNAMT") or 0); val = float(row.get("VALUE") or 0)
            except ValueError: continue
            d = agg.setdefault(p, {}).setdefault(row["CUSIP"].upper(), [0.0, set(), 0.0])
            d[0] += sh; d[1].add(row["ACCESSION_NUMBER"]); d[2] += val
    os.unlink(tmp.name)
    out = {}
    for p, cs in agg.items():
        try: pd = time.strftime("%Y-%m-%d", time.strptime(p, "%d-%b-%Y"))
        except ValueError: pd = p
        out[pd] = {c: [round(v[0]), len(v[1]), round(v[2])] for c, v in cs.items() if len(v[1]) >= 5}
    return out

def i13_map(state, quarter_data, need):
    """CUSIP → 티커: 금액이 큰 CUSIP부터 OpenFIGI(무료)로 확인. 우리 종목을 다 찾으면 멈춤. 한 번에 최대 60번 요청"""
    cmap = state.setdefault("cmap", {}); tried = set(state.setdefault("tried", []))
    found = set(cmap.values())
    cands = sorted(((c, v[2]) for c, v in quarter_data.items() if c not in cmap and c not in tried), key=lambda x: -x[1])
    reqs = 0
    for i in range(0, len(cands), 10):
        if reqs >= 60 or not (need - found): break
        batch = [c for c, _ in cands[i:i + 10]]
        try:
            r = requests.post("https://api.openfigi.com/v3/mapping", json=[{"idType": "ID_CUSIP", "idValue": c} for c in batch], timeout=30)
            reqs += 1
            if r.status_code == 429: time.sleep(30); continue
            for c, res in zip(batch, r.json()):
                tried.add(c)
                tk = next((d.get("ticker") for d in res.get("data") or [] if d.get("exchCode") == "US"), None)
                if tk:
                    tk = tk.replace("/", "-").replace(" ", "-")
                    if tk in need and tk not in found: cmap[c] = tk; found.add(tk)
            time.sleep(2.5)   # 무료 한도: 분당 25번
        except Exception as e: print("figi fail", e); break
    state["tried"] = sorted(tried)
    print("13f map", len(cmap), "of", len(need), "reqs", reqs)

def do_inst13f(us_syms):
    os.makedirs(I13_DIR, exist_ok=True)
    if not SEC_EMAIL: return
    zips = i13_list()[-10:]   # 최근 약 2년 반
    st_p = os.path.join(I13_DIR, "state.json")
    state = load(st_p, {}) or {}
    done = set(state.get("done", []))
    todo = [z for z in zips if z not in done]
    if todo:   # 한 번 돌 때 zip 하나씩 (용량이 커서)
        z = todo[-1]
        t0 = time.time(); res = i13_process(z)
        if res:
            for p, cs in res.items():
                if len(cs) < 2000: continue   # 늦게 낸 옛 분기 신고 몇 건은 버림 (분기 본 묶음만)
                fp = os.path.join(I13_DIR, p + ".json")
                if len(load(fp, {}) or {}) >= len(cs): continue
                save(fp, cs)
            done.add(z); state["done"] = sorted(done)
            print("13f done", z, list(res), round(time.time() - t0))
    for f in os.listdir(I13_DIR):   # 예전에 잘못 저장된 작은 분기 파일 정리
        if re.match(r"\d{4}-\d{2}-\d{2}\.json$", f) and len(load(os.path.join(I13_DIR, f), {}) or {}) < 2000: os.remove(os.path.join(I13_DIR, f))
    periods = sorted(f[:-5] for f in os.listdir(I13_DIR) if re.match(r"\d{4}-\d{2}-\d{2}\.json$", f))
    if not periods: save(st_p, state); return
    latest = load(os.path.join(I13_DIR, periods[-1] + ".json"), {}) or {}
    need = set(us_syms)
    i13_map(state, latest, need)
    save(st_p, state)
    # 종목별 분기 시리즈 → flow 파일에 붙임
    c_of = {}
    for c, t in state["cmap"].items(): c_of.setdefault(t, []).append(c)
    qd = {p: load(os.path.join(I13_DIR, p + ".json"), {}) or {} for p in periods}
    for sym in need:
        cs = c_of.get(sym)
        if not cs: continue
        fp = os.path.join(FLOW_DIR, fname(sym) + ".json")
        f = load(fp, None)
        if not f: continue
        so = f.get("so")
        ser = []
        for p in periods:
            vals = [qd[p][c] for c in cs if c in qd[p]]
            if not vals: continue
            sh = sum(v[0] for v in vals); n = max(v[1] for v in vals)
            ser.append({"q": p, "sh": sh, "n": n, "pct": round(sh / so * 100, 1) if so else None})
        f["i13"] = ser
        save(fp, f)

# ───────── 다모다란식 적정 주가 (FCFF DCF, NYU 애스워스 다모다란 교수의 기본 모델) ─────────
# 1) 매출: 1~5년은 성장률 g, 6~10년은 무위험금리까지 줄어듦  2) 영업이익률: 지금 → 목표 마진으로 10년에 걸쳐 수렴
# 3) 재투자 = 매출 증가분 ÷ 매출/투하자본(효율)  4) 세율: 실효세율 → 법정세율  5) 할인율: 자본비용(WACC) → 10년차엔 성숙기업 수준
# 6) 10년 뒤 영구가치: 성장 = 무위험금리, 재투자율 = g / ROIC   7) 주주가치 = 영업가치 + 현금 − 부채 → 1주당 가치
DCF_DIR = path("dcf")
ERP = 0.045          # 주식 위험 프리미엄 (다모다란이 매달 발표하는 미국 내재 ERP 근처)
KR_CRP = 0.007       # 한국 국가 위험 프리미엄 (다모다란 국가별 자료 근처)
def dcf_run(rev, m0, m_t, g1, s2c, tax_e, tax_m, beta, rf, de, cash, debt, shares, minority=0.0, g_mid=None):
    erp = ERP
    coe = rf + beta * erp
    cod = (rf + 0.02) * (1 - tax_m)
    wacc0 = coe * (1 - de) + cod * de
    wacc_t = rf + 0.045   # 성숙기업 자본비용 (다모다란: 무위험 + 4.5%)
    g_t = rf
    rows, pv, df = [], 0.0, 1.0
    r_prev = rev
    for y in range(1, 11):
        gm_ = g1 if g_mid is None else g_mid
        g = g1 if y == 1 else gm_ if y <= 5 else gm_ - (gm_ - g_t) * (y - 5) / 5   # 1년차 = 내년 예상, 2~5년차 = 지속 가능한 성장, 6~10년차 = 무위험금리까지
        r = r_prev * (1 + g)
        m = m0 + (m_t - m0) * y / 10
        tax = tax_e + (tax_m - tax_e) * max(0, y - 5) / 5
        ebit = r * m
        nopat = ebit * (1 - tax) if ebit > 0 else ebit
        reinv = (r - r_prev) / s2c
        fcff = nopat - reinv
        w = wacc0 if y <= 5 else wacc0 + (wacc_t - wacc0) * (y - 5) / 5
        df /= (1 + w)
        pv += fcff * df
        rows.append({"y": y, "g": round(g * 100, 1), "rev": r, "m": round(m * 100, 1), "fcff": fcff, "w": round(w * 100, 2)})
        r_prev = r
    r11 = r_prev * (1 + g_t)
    nopat11 = r11 * m_t * (1 - tax_m)
    roic_t = wacc_t                            # 다모다란 기본: 성숙기엔 ROIC = 자본비용
    tv = nopat11 * (1 - g_t / roic_t) / (wacc_t - g_t)
    pv_tv = tv * df
    equity = pv + pv_tv + cash - debt - minority
    return {"value": equity / shares if shares else None, "pv10": pv, "pvTV": pv_tv, "wacc0": round(wacc0 * 100, 2), "rows": rows}

def do_dcf(stocks, q):
    os.makedirs(DCF_DIR, exist_ok=True)
    tnx = (q.get("^TNX") or {}).get("price")
    if not tnx:
        try: tnx = (S.get("https://query1.finance.yahoo.com/v8/finance/chart/%5ETNX?range=5d&interval=1d", timeout=15).json()["chart"]["result"][0]["meta"]["regularMarketPrice"])
        except Exception: tnx = 4.2
    rf_us = tnx / 100
    todo = [s for s, st in stocks.items() if not st.get("etf") and not s.startswith("^") and stale("dcf3:" + s, 24 * 3600)][:150]
    def one(sym):
        try:
            r = get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(sym)}?modules=financialData,defaultKeyStatistics,summaryDetail,incomeStatementHistory,earningsTrend,price" + cq())
            if not r or r.status_code != 200: return
            res = r.json()["quoteSummary"]["result"][0]
            fd, ks, sd, pr = (res.get(k) or {} for k in ("financialData", "defaultKeyStatistics", "summaryDetail", "price"))
            ish = ((res.get("incomeStatementHistory") or {}).get("incomeStatementHistory") or [])
            rev = raw(fd, "totalRevenue"); m0 = raw(fd, "operatingMargins"); px = raw(fd, "currentPrice") or raw(pr, "regularMarketPrice")
            shares = raw(ks, "sharesOutstanding") or raw(pr, "sharesOutstanding")
            if not rev or not shares or not px or m0 is None: return
            cash, debt = raw(fd, "totalCash") or 0, raw(fd, "totalDebt") or 0
            beta = raw(sd, "beta") or raw(ks, "beta") or 1.0
            beta = min(max(beta, 0.7), 1.6)   # 다모다란은 업종 평균 베타(대개 0.7~1.6)를 써서 한 회사의 튀는 베타를 다듬음
            kr = is_kr(sym)
            rf = 0.03 + KR_CRP if kr else rf_us
            tax_m = 0.24 if kr else 0.25
            tax_e = tax_m
            if ish:
                pt, tx = raw(ish[0], "incomeBeforeTax"), raw(ish[0], "incomeTaxExpense")
                if pt and pt > 0 and tx is not None: tax_e = min(max(tx / pt, 0.0), 0.35)
            # 성장률: 내년 매출 예상 성장(애널리스트) → 없으면 최근 매출 성장, 0~40%로 제한
            g_est = None
            for t in ((res.get("earningsTrend") or {}).get("trend") or []):
                if t.get("period") == "+1y": g_est = raw(t.get("revenueEstimate") or {}, "growth")
            g_hist = raw(fd, "revenueGrowth")
            g1 = g_est if g_est is not None else (g_hist if g_hist is not None else 0.05)
            g1 = min(max(g1, -0.05), 0.40)
            gm = raw(fd, "grossMargins") or 0.4
            # 목표 영업이익률: 지금 이익을 내면 지금과 매출총이익률의 40% 중 큰 쪽(최대 60%), 적자면 매출총이익률의 30%까지 회복 가정
            m_t = min(max(m0, gm * 0.4), 0.60) if m0 > 0 else max(gm * 0.3, 0.05)
            # 경기를 타는 회사(반도체 등): 지금 이익률이 최근 4년 평균보다 30% 넘게 높으면 '꼭대기'일 수 있어 평균 쪽으로 되돌림 (다모다란의 정상화 이익률)
            hist_m = [raw(x, "operatingIncome") / raw(x, "totalRevenue") for x in ish if raw(x, "totalRevenue") and raw(x, "operatingIncome") is not None]
            if len(hist_m) < 3:   # Yahoo 요약에 없으면 백테스트용으로 받아 둔 연간 실적(최근 4년+)에서
                bf = (load(os.path.join(BT_DIR, fname(sym) + ".json"), {}) or {}).get("f") or {}
                yrs = sorted(bf.items(), key=lambda kv: int(kv[0]))[-4:]
                hist_m = [v["OperatingIncome"] / v["TotalRevenue"] for _, v in yrs if v.get("TotalRevenue") and v.get("OperatingIncome") is not None]
            avg_m = sum(hist_m) / len(hist_m) if len(hist_m) >= 3 else None
            if avg_m is not None and avg_m > 0 and m0 > avg_m * 1.3: m_t = min(m_t, (m0 + avg_m) / 2)
            mcap = px * shares
            de = debt / (debt + mcap) if debt + mcap else 0
            ic = (raw(ks, "bookValue") or 0) * shares + debt - cash
            s2c = rev / ic if ic and ic > 0 else 1.5
            s2c = min(max(s2c, 0.8), 4.0)
            inp = {"rev": rev, "m0": m0, "mT": m_t, "g1": g1, "s2c": s2c, "taxE": tax_e, "taxM": tax_m, "beta": beta, "rf": rf, "de": de,
                   "cash": cash, "debt": debt, "shares": shares, "px": px, "gSrc": "애널리스트 내년 매출 예상" if g_est is not None else "최근 매출 성장률", "erp": ERP, "kr": kr, "avgM": avg_m}
            # 2~5년차 성장: 큰 회사일수록 빠르게 크기 어려움 (매출 규모별 상한) — 다모다란이 강조하는 '규모의 한계'
            rev_usd = rev / ((q.get("KRW=X") or {}).get("price") or 1400) if kr else rev
            cap_g = 0.30 if rev_usd < 5e9 else 0.22 if rev_usd < 30e9 else 0.15 if rev_usd < 150e9 else 0.10
            g_mid = min(g1 if g1 <= 0.15 else 0.15 + (g1 - 0.15) * 0.5, cap_g)
            inp["gMid"] = g_mid
            sc = {}
            for name, gm_, mm_ in (("bear", 0.6, 0.8), ("base", 1.0, 1.0), ("bull", 1.3, 1.15)):
                g_ = g1 * gm_ if g1 > 0 else g1
                gmid_ = g_mid * gm_ if g_mid > 0 else g_mid
                out = dcf_run(rev, m0, min(m_t * mm_, 0.6), g_, s2c, tax_e, tax_m, beta, rf, de, cash, debt, shares, g_mid=gmid_)
                sc[name] = {"value": out["value"], "g1": g_, "gMid": gmid_, "mT": min(m_t * mm_, 0.6), "up": (out["value"] / px - 1) * 100 if out["value"] else None,
                            "pvTV": out["pvTV"], "pv10": out["pv10"], "wacc": out["wacc0"], **({"rows": out["rows"]} if name == "base" else {})}
            save(os.path.join(DCF_DIR, fname(sym) + ".json"), {"at": int(NOW * 1000), "in": inp, "sc": sc})
            mark("dcf3:" + sym)
        except Exception as e: print("dcf fail", sym, e)
    with ThreadPoolExecutor(6) as ex: list(ex.map(one, todo))
    print("dcf", len(todo), "rf", rf_us)

# ───────── 종목 하나 볼 때 핵심 4가지: 매출 추세 · 영업현금흐름 · 현금 보유 · (사업 방향은 앱에서 AI) ─────────
FUND_DIR = path("fund2")
FUND_TYPES = ["TotalRevenue", "OperatingIncome", "OperatingCashFlow", "FreeCashFlow", "CashCashEquivalentsAndShortTermInvestments", "TotalDebt", "NetIncome"]
def fund_series(sym):
    types = ",".join(p + t for p in ("annual", "quarterly") for t in FUND_TYPES)
    r = get(f"https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{urllib.parse.quote(sym)}?symbol={urllib.parse.quote(sym)}&type={types}&period1=1420070400&period2={int(NOW)}")
    if not r or r.status_code != 200: return None
    out = {"a": {}, "q": {}}
    for res in (r.json().get("timeseries") or {}).get("result") or []:
        ty = ((res.get("meta") or {}).get("type") or [""])[0]
        per = "a" if ty.startswith("annual") else "q"; k = ty.replace("annual", "").replace("quarterly", "")
        for v in res.get(ty) or []:
            if v and v.get("asOfDate") and (v.get("reportedValue") or {}).get("raw") is not None:
                out[per].setdefault(v["asOfDate"], {})[k] = v["reportedValue"]["raw"]
    return out

def fund_verdicts(a, q):
    """숫자 → 한 줄 판정 (초보도 보기 쉽게)"""
    A = sorted(a.items()); Q = sorted(q.items())
    rev = [(d, v["TotalRevenue"]) for d, v in A if v.get("TotalRevenue")]
    qrev = [(d, v["TotalRevenue"]) for d, v in Q if v.get("TotalRevenue")]
    res = {}
    # 매출 추세
    if len(rev) >= 2:
        yoy = rev[-1][1] / rev[-2][1] - 1
        n = min(3, len(rev) - 1); cagr = (rev[-1][1] / rev[-1 - n][1]) ** (1 / n) - 1 if rev[-1 - n][1] > 0 else None
        ups = sum(1 for i in range(1, len(rev)) if rev[i][1] > rev[i - 1][1])
        qy = [(qrev[i][1] / qrev[i - 4][1] - 1) for i in range(4, len(qrev)) if qrev[i - 4][1] > 0]
        trend = "가속" if len(qy) >= 2 and qy[-1] > qy[-2] + 0.03 else "둔화" if len(qy) >= 2 and qy[-1] < qy[-2] - 0.03 else "비슷"
        q_last = qy[-1] if qy else None
        v = "bad" if yoy < 0 or (q_last is not None and q_last < -0.1) else "good" if yoy > 0.1 and ups >= len(rev) - 2 and (q_last is None or q_last > 0) else "mid"
        res["rev"] = {"v": v, "yoy": yoy, "cagr": cagr, "n": n, "ups": ups, "years": len(rev) - 1, "qYoy": qy[-1] if qy else None, "trend": trend if qy else None}
    # 영업현금흐름
    ocf = [(d, v["OperatingCashFlow"]) for d, v in A if v.get("OperatingCashFlow") is not None]
    qocf = [v["OperatingCashFlow"] for d, v in Q if v.get("OperatingCashFlow") is not None]
    ttm = sum(qocf[-4:]) if len(qocf) >= 4 else (ocf[-1][1] if ocf else None)
    if ocf or ttm is not None:
        pos = sum(1 for _, x in ocf if x > 0)
        nis = [v.get("NetIncome") for d, v in A if v.get("NetIncome") is not None]
        qual = (ocf[-1][1] / nis[-1]) if ocf and nis and nis[-1] and nis[-1] > 0 else None
        v = "good" if ttm and ttm > 0 and pos == len(ocf) else "bad" if ttm is not None and ttm < 0 else "mid"
        res["ocf"] = {"v": v, "ttm": ttm, "pos": pos, "years": len(ocf), "qual": qual}
    # 현금 보유
    lastQ = next((v for d, v in reversed(Q) if v.get("CashCashEquivalentsAndShortTermInvestments") is not None), None) or next((v for d, v in reversed(A) if v.get("CashCashEquivalentsAndShortTermInvestments") is not None), None)
    if lastQ:
        cash = lastQ.get("CashCashEquivalentsAndShortTermInvestments"); debt = lastQ.get("TotalDebt") or 0
        burn = -ttm if ttm is not None and ttm < 0 else None
        fcf_q = [v.get("FreeCashFlow") for d, v in Q if v.get("FreeCashFlow") is not None]
        fcf_ttm = sum(fcf_q[-4:]) if len(fcf_q) >= 4 else None
        if fcf_ttm is not None and fcf_ttm < 0: burn = max(burn or 0, -fcf_ttm)
        runway = cash / burn * 12 if burn else None
        v = "good" if cash >= debt and not burn else "bad" if runway is not None and runway < 18 else "mid"
        res["cash"] = {"v": v, "cash": cash, "debt": debt, "net": cash - debt, "burn": burn, "runway": runway}
    return res

def do_fund2(stocks):
    os.makedirs(FUND_DIR, exist_ok=True)
    todo = [s for s, st in stocks.items() if not st.get("etf") and not s.startswith("^") and stale("fd3:" + s, 3 * 86400)][:150]
    def one(sym):
        try:
            f = fund_series(sym)
            if not f: return
            # 매출은 백테스트용으로 받아 둔 10년치(SEC)로 앞쪽을 채움
            bf = (load(os.path.join(BT_DIR, fname(sym) + ".json"), {}) or {}).get("f") or {}
            for k, v in bf.items():
                d = time.strftime("%Y-%m-%d", time.gmtime(int(k)))
                if v.get("TotalRevenue") and not any(abs(int(time.mktime(time.strptime(x, "%Y-%m-%d"))) - int(k)) < 40 * 86400 for x in f["a"]):
                    f["a"][d] = {kk: vv for kk, vv in v.items() if kk in ("TotalRevenue", "OperatingIncome", "FreeCashFlow")}
            a = dict(sorted(f["a"].items())[-10:]); q = dict(sorted(f["q"].items())[-8:])
            save(os.path.join(FUND_DIR, fname(sym) + ".json"), {"at": int(NOW * 1000), "a": a, "q": q, "verdict": fund_verdicts(a, q)})
            mark("fd3:" + sym)
        except Exception as e: print("fund2 fail", sym, e)
    with ThreadPoolExecutor(6) as ex: list(ex.map(one, todo))
    print("fund2", len(todo))

def do_signals(stocks, q):
    """내 목록 + S&P 500 전 종목의 신호를 계산해서 signals.json 으로 (앱·웹앱의 '매수 신호 많은 종목' 화면용)"""
    sp = load(path("sp500.json"), {}) or {}
    names = {m[0]: m[1] for m in sp.get("m", [])}
    sectors = {m[0]: m[2] for m in sp.get("m", [])}
    # S&P 500 중 내 목록에 없는 종목은 하루 1번 차트만 받아 둠
    extra = [m for m in names if m not in stocks]
    def do_chart(sym):
        try:
            f = fname(sym)
            if stale("d:" + sym, 20 * 3600) or not os.path.exists(path("c", f + ".d.json")):
                c = chart(sym, "2y", "1d")
                if c: save(path("c", f + ".d.json"), c); mark("d:" + sym)
            if stale("w:" + sym, 20 * 3600) or not os.path.exists(path("c", f + ".w.json")):
                c = chart(sym, "10y", "1wk")
                if c: save(path("c", f + ".w.json"), c); mark("w:" + sym)
        except Exception as e: print("chart fail", sym, e)
    with ThreadPoolExecutor(6) as ex: list(ex.map(do_chart, extra))
    spq = sp.get("q", {})
    IND = load(path("ind.json"), {}) or {}
    rows = {}
    for sym in list(stocks) + extra:
        f = fname(sym)
        daily, weekly = closes_since(path("c", f + ".d.json"), 366), closes_since(path("c", f + ".w.json"), 5 * 365.25)
        px = (q.get(sym) or {}).get("price") or (spq.get(sym) or [None, None])[1] or (daily[-1] if daily else None)
        if not px or not (daily or weekly): continue
        if daily: daily[-1] = px
        st = stocks.get(sym) or {}
        sig = price_signals(daily, weekly, px, sym.startswith("^"), sym)
        if not sig: continue
        rows[sym] = {"n": st.get("ko") or names.get(sym, sym), "etf": bool(st.get("etf")), "my": sym in stocks, "sp": sym in names,
                     "sec": sectors.get(sym, ""), "ind": IND.get(sym, ""), "s": sig, "p": rnd(px)}
    bench = {b: rnd((q.get(b) or {}).get("price")) for b in BENCH}
    try: picks = do_picks(rows)
    except Exception as e: print("picks fail", e); picks = {}
    try: pick_snapshot(picks, {**rows, "^GSPC": {"p": rnd((q.get("^GSPC") or {}).get("price"))}})
    except Exception as e: print("pick snapshot fail", e)
    try: do_backtest(["^GSPC"] + [s for s, r in rows.items() if not r.get("etf") and not s.startswith("^")], (q.get("KRW=X") or {}).get("price") or 1400)
    except Exception as e: print("backtest fail", e)
    save(path("signals.json"), {"at": int(NOW * 1000), "rows": rows, "bench": bench, "picks": picks})
    weekly_snapshot(rows, bench)
    good = sorted(rows.items(), key=lambda kv: -sum(1 for x in kv[1]["s"] if x[2] == 2))[:5]
    print("signals", len(rows), [(k, sum(1 for x in v["s"] if x[2] == 2)) for k, v in good])

# ───────── 섹터 추천 종목 자동 채우기 (일주일에 1번) ─────────
# 미국: 섹터 대표 테마 ETF의 보유 상위 종목 · 한국: 네이버 증권 '테마별 시세'
FILL = {  # 섹터: ([미국 테마 ETF], [네이버 테마 이름에 들어간 말], 업종·사업설명이 맞아야 하는 조건)
    # ETF 보유 종목엔 테마와 상관없는 대형주(아마존 등)도 섞여 있어서, 업종·사업설명이 섹터와 맞는 종목만 받음
    "양자컴퓨팅": (["QTUM"], ["양자"], r"quantum"),
    "사이버보안": (["CIBR", "HACK", "BUG"], ["보안"], r"cyber|security"),
    "생명과학": (["XBI", "IBB"], ["바이오", "유전자"], r"biotech|drug manufacturers|medical|diagnostic"),
    "AI·반도체": (["SMH", "SOXX"], ["HBM", "반도체"], r"semiconductor"),
    "우주항공": (["UFO", "ARKX", "ROKT"], ["우주"], r"space|satellite|launch vehicle"),
    "원자력·전력": (["NLR", "URA", "NUKZ", "GRID"], ["원자력", "전력설비", "전선"], r"uranium|nuclear|utilities|electrical equipment|power generation"),
    "로봇·자율주행": (["BOTZ", "ROBO"], ["로봇"], r"robot|automation|autonomous"),
    "AI 소프트웨어": (["IGV", "AIQ", "WCLD"], ["인공지능"], r"software"),
    "AI 인프라·데이터센터": (["DTCR", "SRVR"], ["데이터센터"], r"data cent"),
    "핀테크·디지털자산": (["ARKF", "FINX", "IPAY"], ["핀테크", "가상화폐", "스테이블"], r"credit services|capital markets|financial data|payment|crypto|blockchain|stablecoin"),
    "방산·드론": (["ITA", "XAR", "PPA"], ["방위산업", "드론"], r"aerospace & defense|defense"),
    "클린에너지·ESS": (["ICLN", "TAN", "QCLN"], ["2차전지", "태양광", "ESS"], r"solar|renewable|battery|batteries|energy storage|fuel cell"),
    "화장품·뷰티": ([], ["화장품"], r"cosmetic|beauty|personal products"),
    "고배당": (["SCHD", "VYM", "HDV"], [], r""),
}
FILL_VER = 7
FILL_TARGET, FILL_MAX_ADD = 15, 8          # 섹터당 15개까지 채우되, 한 번에 최대 8개
US_MIN_CAP, KR_MIN_CAP_KRW = 2e9, 3e11      # 미국 20억 달러 · 한국 3,000억 원 이상만

def etf_top(sym):
    r = get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(sym)}?modules=topHoldings" + cq())
    try: hs = r.json()["quoteSummary"]["result"][0]["topHoldings"]["holdings"]
    except Exception: return []
    return [(h.get("symbol") or "").replace(".", "-") for h in hs if h.get("symbol") and re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", h.get("symbol") or "")]

# 이름 검색으로도 후보를 찾음 — 새로 상장해서 아직 테마 ETF에 안 들어간 종목(예: 퀀티뉴엄 QNT)까지
FILL_SEARCH = {"양자컴퓨팅": ["quantum computing", "quantum computer", "quantum"], "사이버보안": ["cybersecurity"],
               "우주항공": ["space technology", "satellite"], "로봇·자율주행": ["robotics", "humanoid robot"],
               "원자력·전력": ["nuclear", "small modular reactor"], "AI 인프라·데이터센터": ["data center"],
               "핀테크·디지털자산": ["stablecoin", "crypto exchange"], "방산·드론": ["drone", "defense"]}

def ysearch(q):
    r = get("https://query2.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode({"q": q, "quotesCount": 25, "newsCount": 0}))
    try: qs = r.json().get("quotes") or []
    except Exception: qs = []
    return [x["symbol"] for x in qs if x.get("quoteType") == "EQUITY" and re.fullmatch(r"[A-Z]{1,5}(-[A-Z])?", x.get("symbol") or "")]

PROFILE = {}
def fits(sym, pattern):
    """업종 + 사업설명 앞부분이 섹터 조건에 맞는지"""
    if sym not in PROFILE:
        r = get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(sym)}?modules=assetProfile" + cq())
        try: ap = r.json()["quoteSummary"]["result"][0].get("assetProfile") or {}
        except Exception: ap = {}
        # 토스처럼 '본업'으로만 판단: 업종 + 사업설명 첫 문장(약 200자)만 봄 (뒤쪽에 곁다리로 나온 말은 무시)
        PROFILE[sym] = f"{ap.get('sector', '')} {ap.get('industry', '')} {(ap.get('longBusinessSummary') or '')[:200]}".lower()
    return bool(re.search(pattern, PROFILE[sym]))

def naver_text(url):
    r = get(url)
    if not r or r.status_code != 200: return ""
    return r.content.decode("euc-kr", "ignore")

NAVER_THEMES = None
def naver_theme_stocks(words):
    """네이버 증권 테마 → 종목 (m.stock.naver.com 공개 API)"""
    global NAVER_THEMES
    if NAVER_THEMES is None:
        NAVER_THEMES = {}
        for page in range(1, 5):
            r = get(f"https://m.stock.naver.com/api/stocks/theme?page={page}&pageSize=100")
            try: groups = r.json().get("groups") or []
            except Exception: groups = []
            for g in groups: NAVER_THEMES[g["name"]] = g["no"]
            if len(groups) < 100: break
        print("naver themes", len(NAVER_THEMES))
    out, dbg = [], True
    for name, no in NAVER_THEMES.items():
        if not any(w in name for w in words): continue
        r = get(f"https://m.stock.naver.com/api/stocks/theme/{no}?page=1&pageSize=100")
        try: j = r.json()
        except Exception: j = {}
        found = []
        def visit(x):
            if isinstance(x, dict):
                code = x.get("itemCode") or x.get("reutersCode") or x.get("code")
                nm = x.get("stockName") or x.get("itemName") or x.get("name")
                if isinstance(code, str) and re.fullmatch(r"\d{6}", code) and isinstance(nm, str): found.append((code, nm.strip()))
                for v in x.values(): visit(v)
            elif isinstance(x, list):
                for v in x: visit(v)
        visit(j)
        if dbg: print("  naver theme", name, no, len(found), str(j)[:160]); dbg = False
        for f in found:
            if f not in out: out.append(f)
    return out

def do_fill(catalog):
    old = load(path("fill.json"), None)
    if old and old.get("v") == FILL_VER and not stale("fill", 7 * 86400): return old
    have = {x["t"] for s in catalog for x in s["stocks"]}
    rate = (quotes(["KRW=X"]).get("KRW=X") or {}).get("price") or 1400
    res, ok = {}, {}
    for sec_name, (etfs, words, must) in FILL.items():
        sec = next((s for s in catalog if s["name"] == sec_name), None)
        if not sec: continue
        room = max(0, min(FILL_MAX_ADD, FILL_TARGET - len(sec["stocks"])))
        cand = {}
        for e in etfs:
            for t in etf_top(e):
                if t not in have: cand.setdefault(t, {"t": t, "src": f"{e} 보유 상위"})
        for q_ in FILL_SEARCH.get(sec_name, []):
            for t in ysearch(q_):
                if t not in have: cand.setdefault(t, {"t": t, "src": "이름 검색"})
        for code, nm in (naver_theme_stocks(words) if words else []):
            for suf in (".KS", ".KQ"):
                if code + suf in have: break
            else: cand.setdefault(code, {"t": code, "ko": nm, "src": "네이버 테마", "kr": True})
        # 한국 종목은 코스피(.KS)·코스닥(.KQ) 둘 다 물어봐서 시세가 나오는 쪽으로
        ask = [c["t"] for c in cand.values() if not c.get("kr")] + [c["t"] + suf for c in cand.values() if c.get("kr") for suf in (".KS", ".KQ")]
        qs = quotes(ask) if ask else {}
        rows = []
        for c in cand.values():
            if c.get("kr"):
                hit = next((c["t"] + suf for suf in (".KS", ".KQ") if (qs.get(c["t"] + suf) or {}).get("cap")), None)
                if not hit: continue
                cap = qs[hit]["cap"]
                if cap < KR_MIN_CAP_KRW: continue
                if must and not fits(hit, must): continue   # 네이버 테마엔 곁다리 종목(통신사 등)이 많아서 본업 확인
                rows.append({"t": hit, "ko": c["ko"], "capUsd": cap / rate, "src": c["src"]})
            else:
                qq = qs.get(c["t"]) or {}
                if (qq.get("cap") or 0) < US_MIN_CAP: continue
                if must and not fits(c["t"], must): continue
                if not must and sec_name == "고배당" and not ((qq.get("divRate") or 0) / (qq.get("price") or 1) >= 0.03): continue
                rows.append({"t": c["t"], "ko": qq.get("sname") or qq.get("name") or c["t"], "capUsd": qq["cap"], "src": c["src"]})
        rows.sort(key=lambda x: -x["capUsd"])
        res[sec_name] = rows[:room]
        ok[sec_name] = [r["t"] for r in rows]   # 조건을 통과한 전체 — 앱은 예전에 자동으로 넣었는데 여기 없는 종목을 뺌
        print("fill", sec_name, [r["t"] for r in res[sec_name]])
    out = {"at": int(NOW * 1000), "v": FILL_VER, "sectors": res, "ok": ok}
    save(path("fill.json"), out); mark("fill")
    return out

# ───────── 경제 캘린더 (발표 일정 · 실제 수치 · 발표일 주가 반응) ─────────
FRED_KEY = os.environ.get("FRED_API_KEY", "")
# (FRED 발표 ID, 시리즈, 이름, 값 계산: yoy=전년비 %, mom=전월비 %, chg=전월 대비 증감, lvl=그대로, 단위, 설명)
ECON = [
    (10, "CPIAUCSL", "소비자물가(CPI)", "yoy", "%", "물가가 1년 전보다 얼마나 올랐는지. 예상보다 높으면 금리 인하 기대가 줄어 주가에 부담"),
    (10, "CPILFESL", "근원 CPI (식품·에너지 제외)", "yoy", "%", "변동 큰 식품·에너지를 뺀 물가. 연준이 더 중요하게 봐요"),
    (50, "PAYEMS", "비농업 고용 (고용보고서)", "chg", "천 명", "한 달 동안 늘어난 일자리 수. 너무 강하면 금리 부담, 너무 약하면 경기 걱정"),
    (50, "UNRATE", "실업률", "lvl", "%", "일자리를 찾는데 못 구한 사람 비율. 빠르게 오르면 경기 침체 신호"),
    (46, "PPIFIS", "생산자물가(PPI)", "yoy", "%", "기업이 받는 가격. 소비자물가보다 먼저 움직이는 경우가 많아요"),
    (54, "PCEPILFE", "근원 PCE 물가", "yoy", "%", "연준이 목표(2%)로 삼는 물가 지표"),
    (53, "A191RL1Q225SBEA", "GDP 성장률 (연율)", "lvl", "%", "경제가 얼마나 성장했는지 (분기)"),
    (9, "RSAFS", "소매판매", "mom", "%", "소비가 한 달 전보다 얼마나 늘었는지. 미국 경제의 70%가 소비"),
    (180, "ICSA", "신규 실업수당 청구", "lvl", "건", "매주 새로 실업수당을 신청한 사람 수. 늘어나면 고용 둔화 신호"),
]
FF_KO = {"CPI m/m": "소비자물가 (전월비)", "CPI y/y": "소비자물가 (전년비)", "Core CPI m/m": "근원 소비자물가 (전월비)", "Non-Farm Employment Change": "비농업 고용",
         "Unemployment Rate": "실업률", "PPI m/m": "생산자물가 (전월비)", "Core PPI m/m": "근원 생산자물가 (전월비)", "Core PCE Price Index m/m": "근원 PCE 물가 (전월비)",
         "Advance GDP q/q": "GDP 속보치", "Prelim GDP q/q": "GDP 잠정치", "Final GDP q/q": "GDP 확정치", "Retail Sales m/m": "소매판매", "Core Retail Sales m/m": "근원 소매판매",
         "Unemployment Claims": "신규 실업수당 청구", "Federal Funds Rate": "기준금리 결정 (FOMC)", "FOMC Statement": "FOMC 성명", "FOMC Press Conference": "파월 의장 기자회견",
         "FOMC Meeting Minutes": "FOMC 의사록", "ISM Manufacturing PMI": "ISM 제조업 지수", "ISM Services PMI": "ISM 서비스업 지수", "JOLTS Job Openings": "구인건수 (JOLTS)",
         "ADP Non-Farm Employment Change": "ADP 민간 고용", "CB Consumer Confidence": "소비자신뢰지수", "Prelim UoM Consumer Sentiment": "미시간대 소비심리 (예비)",
         "Revised UoM Consumer Sentiment": "미시간대 소비심리 (확정)", "Average Hourly Earnings m/m": "시간당 임금 (전월비)", "Durable Goods Orders m/m": "내구재 주문",
         "Core Durable Goods Orders m/m": "근원 내구재 주문", "Pending Home Sales m/m": "잠정 주택판매", "New Home Sales": "신규 주택판매", "Existing Home Sales": "기존 주택판매",
         "Building Permits": "건축허가", "Housing Starts": "주택착공", "Empire State Manufacturing Index": "뉴욕 제조업 지수", "Philly Fed Manufacturing Index": "필라델피아 제조업 지수",
         "Flash Manufacturing PMI": "제조업 PMI (예비)", "Flash Services PMI": "서비스업 PMI (예비)", "Personal Spending m/m": "개인소비", "Personal Income m/m": "개인소득",
         "Trade Balance": "무역수지", "Crude Oil Inventories": "원유 재고", "Prelim GDP Price Index q/q": "GDP 물가지수", "Employment Cost Index q/q": "고용비용지수"}

# Forex Factory 이름 → Nasdaq 경제 캘린더 이름 (앱이 발표 직후 실제치를 바로 받아올 때 씀)
FF_NQ = {"CPI m/m": "CPI", "CPI y/y": "CPI", "Core CPI m/m": "Core CPI", "Non-Farm Employment Change": "Nonfarm Payrolls",
         "Unemployment Rate": "Unemployment Rate", "PPI m/m": "PPI", "Core PPI m/m": "Core PPI", "Core PCE Price Index m/m": "Core PCE Price Index",
         "Advance GDP q/q": "GDP", "Prelim GDP q/q": "GDP", "Final GDP q/q": "GDP", "Retail Sales m/m": "Retail Sales",
         "Core Retail Sales m/m": "Core Retail Sales", "Unemployment Claims": "Initial Jobless Claims", "Federal Funds Rate": "Fed Interest Rate Decision",
         "ISM Manufacturing PMI": "ISM Manufacturing PMI", "ISM Services PMI": "ISM Non-Manufacturing PMI", "JOLTS Job Openings": "JOLTS Job Openings",
         "ADP Non-Farm Employment Change": "ADP Nonfarm Employment Change", "CB Consumer Confidence": "CB Consumer Confidence",
         "Average Hourly Earnings m/m": "Average Hourly Earnings (MoM)", "Prelim UoM Consumer Sentiment": "Michigan Consumer Sentiment",
         "Revised UoM Consumer Sentiment": "Michigan Consumer Sentiment", "Durable Goods Orders m/m": "Durable Goods Orders (MoM)",
         "Core Durable Goods Orders m/m": "Core Durable Goods Orders (MoM)", "Prelim GDP Price Index q/q": "GDP Price Index (QoQ)"}

def fred(path_, **params):
    params.update(api_key=FRED_KEY, file_type="json")
    r = get("https://api.stlouisfed.org/fred/" + path_ + "?" + urllib.parse.urlencode(params))
    try: return r.json() if r and r.status_code == 200 else None
    except Exception: return None

def day_moves(sym):
    d = load(path("h", fname(sym) + ".json"))
    if not d: return {}
    out, prev = {}, None
    for t, c in zip(d["t"], d["c"]):
        if c is None: continue
        if prev: out[time.strftime("%Y-%m-%d", time.gmtime(t))] = (c / prev - 1) * 100
        prev = c
    return out

def ff_week(which):
    r = get(f"https://nfs.faireconomy.media/ff_calendar_{which}.json")
    try: return r.json() if r and r.status_code == 200 else []
    except Exception: return []

NQ_HDR = {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
# 지표별 Nasdaq 경제 캘린더 이름 (예상치·첫 발표 실제치를 여기서 가져옴)
# 같은 이름에 전월비·전년비가 같이 있어서(예: CPI 두 줄), 우리 수치와 가장 가까운 줄을 고름
NQ_NAMES = {"CPIAUCSL": ["CPI (YoY)", "CPI"], "CPILFESL": ["Core CPI (YoY)", "Core CPI"], "PAYEMS": ["Nonfarm Payrolls"], "UNRATE": ["Unemployment Rate"],
            "PPIFIS": ["PPI (YoY)", "PPI"], "PCEPILFE": ["Core PCE Price Index (YoY)", "Core PCE Price Index", "Core PCE Prices"],
            "A191RL1Q225SBEA": ["GDP (QoQ)", "GDP", "GDP Annualized"], "RSAFS": ["Retail Sales (MoM)", "Retail Sales"], "ICSA": ["Initial Jobless Claims"]}
def nq_num(x):
    x = (x or "").replace("&nbsp;", "").replace(",", "").strip()
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*([KMB%]?)", x)
    if not m: return None
    v = float(m.group(1))
    return v * {"K": 1e3, "M": 1e6, "B": 1e9}.get(m.group(2), 1)
def nq_on(date, cache):
    """date(미국 날짜)에 나온 발표. Nasdaq API는 ?date= 다음 날로 물어야 그날 발표가 나와요 (시간대 차이)"""
    import datetime as _dt
    return nq_day((_dt.date.fromisoformat(date) + _dt.timedelta(days=1)).isoformat(), cache)

def nq_day(date, cache):
    """그날 미국 경제지표 발표 (이름 → (실제, 예상)). 지난 날짜는 바뀌지 않으니 한 번 받으면 저장"""
    if date in cache and cache[date] and isinstance(next(iter(cache[date].values())), list) and cache[date] and isinstance(next(iter(cache[date].values()))[0], list): return cache[date]
    r = get(f"https://api.nasdaq.com/api/calendar/economicevents?date={date}", headers=NQ_HDR)
    try: rows = r.json()["data"]["rows"] or []
    except Exception: return {}
    out = {}
    for x in rows:
        if x.get("country") != "United States": continue
        a, c = nq_num(x.get("actual")), nq_num(x.get("consensus"))
        if a is not None or c is not None: out.setdefault(x["eventName"].strip(), []).append([a, c])
    if out and date < time.strftime("%Y-%m-%d", time.gmtime(NOW - 2 * 86400)): cache[date] = out
    return out
    return out

# ───────── 미국 기준금리(FOMC) 발표일: 연준 공식 일정 + 지금 금리 + 지난 결정 ─────────
MONTHS_EN = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], 1)}
def do_fomc():
    out_p = path("fomc.json")
    old = load(out_p, {}) or {}
    if old.get("at") and NOW - old["at"] / 1000 < 12 * 3600 and old.get("v") == 1: return old
    from zoneinfo import ZoneInfo
    import datetime as dt
    meets = []
    try:
        r = get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm")
        html = r.text if r and r.status_code == 200 else ""
        for ym in re.finditer(r"(\d{4}) FOMC Meetings</a>", html):
            year = int(ym.group(1)); seg = html[ym.end(): html.find("FOMC Meetings</a>", ym.end()) if "FOMC Meetings</a>" in html[ym.end():] else len(html)]
            for mm in re.finditer(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<', seg, re.S):
                mon_txt, days_txt = mm.group(1).strip(), mm.group(2).strip()
                sep = "*" in days_txt
                mon_last = mon_txt.split("/")[-1].strip(); day_last = re.findall(r"\d+", days_txt)
                if mon_last not in MONTHS_EN or not day_last: continue
                d = dt.datetime(year, MONTHS_EN[mon_last], int(day_last[-1]), 14, 0, tzinfo=ZoneInfo("America/New_York"))   # 결정 발표: 마지막 날 오후 2시(미국 동부)
                meets.append({"d": d.strftime("%Y-%m-%d"), "ms": int(d.timestamp() * 1000), "sep": sep, "days": f"{mon_txt} {days_txt.replace('*', '')}"})
    except Exception as e: print("fomc cal fail", e)
    meets = sorted({m["d"]: m for m in meets}.values(), key=lambda m: m["ms"])
    rate, hist = old.get("rate"), old.get("hist", [])
    if FRED_KEY:
        try:
            obs = lambda sid: [(o["date"], float(o["value"])) for o in fred("series/observations", series_id=sid, observation_start=time.strftime("%Y-%m-%d", time.gmtime(NOW - 6 * 365 * 86400))).get("observations", []) if o["value"] not in (".", "")]
            up_, lo_ = obs("DFEDTARU"), dict(obs("DFEDTARL"))
            if up_:
                rate = {"hi": up_[-1][1], "lo": lo_.get(up_[-1][0]), "asof": up_[-1][0]}
                hist, prev = [], None
                for d, v in up_:
                    if prev is not None and v != prev: hist.append({"d": d, "hi": v, "lo": lo_.get(d), "chg": round(v - prev, 2)})
                    prev = v
        except Exception as e: print("fomc fred fail", e)
    sp = day_moves("^GSPC")
    for m in meets:
        if m["ms"] < NOW * 1000:
            m["spx"] = sp.get(m["d"])
            ch = next((h for h in hist if h["d"] >= m["d"] and (dt.date.fromisoformat(h["d"]) - dt.date.fromisoformat(m["d"])).days <= 2), None)
            m["chg"] = ch["chg"] if ch else 0.0
    res = {"at": int(NOW * 1000), "v": 1, "meetings": meets, "rate": rate, "hist": hist[-12:]}
    save(out_p, res)
    print("fomc", len(meets), "rate", rate, "next", next((m["d"] for m in meets if m["ms"] > NOW * 1000), None))
    return res

# ───────── 연준 '첫 금리 인상' 이후 S&P 500 — 인상 사이클끼리 같은 날짜 축으로 비교 ─────────
def do_hikes():
    out_p = path("hikes.json")
    old = load(out_p, {}) or {}
    if old.get("at") and NOW - old["at"] / 1000 < 12 * 3600 and old.get("v") == 4 and os.path.exists(path("rates.json")): return old
    if not FRED_KEY: return old
    import datetime as dt
    D = dt.date.fromisoformat
    def obs(sid, start):
        j = fred("series/observations", series_id=sid, observation_start=start) or {}
        return [(o["date"], float(o["value"])) for o in j.get("observations", []) if o["value"] not in (".", "")]
    rate = obs("DFEDTAR", "1990-01-01") + obs("DFEDTARU", "2008-12-16")   # 2008-12-16부터는 목표 범위 상단
    if not rate: return old
    # 지수 차트 밑에 같이 그릴 기준금리: 바뀐 날만 [날짜, 금리(상단)] — 1990년부터
    steps, pv = [], None
    for d, v in rate:
        if pv is None or abs(v - pv) > 1e-9: steps.append([d, v])
        pv = v
    steps.append([rate[-1][0], rate[-1][1]])
    # 10년물 국채금리: 미국 DGS10(매일) · 한국 국고채 10년(OECD 장기금리, 매달) — 2015년부터
    us10 = [[d, round(v, 2)] for d, v in obs("DGS10", "2015-01-01")]
    kr10 = [[d, round(v, 2)] for d, v in obs("IRLTLT01KRM156N", "2015-01-01")]
    save(path("rates.json"), {"at": int(NOW * 1000), "us": steps, "kr": kr_rate_steps(), "us10": us10, "kr10": kr10})
    # 금리가 바뀐 날만 뽑아서 '첫 인상' 찾기: 직전 변경이 인하였거나, 직전 인상 뒤 1년 넘게 안 올렸으면 새 인상 사이클
    chg, prev = [], None
    for d, v in rate:
        if prev is not None and abs(v - prev) > 1e-9: chg.append((d, round(v - prev, 2), v))
        prev = v
    firsts, last_hike, last_dir = [], None, None
    for d, c, v in chg:
        if c > 0 and (last_dir is None or last_dir < 0 or (last_hike and (D(d) - D(last_hike)).days > 365)):
            if D(d).year >= 1993: firsts.append(d)
        if c > 0: last_hike = d
        last_dir = 1 if c > 0 else -1
    sp = chart("^GSPC", "max", "1d")
    if not sp or not firsts: return old
    days = [(time.strftime("%Y-%m-%d", time.gmtime(t)), c) for t, c in zip(sp["t"], sp["c"])]
    rate_on = lambda day: next((v for d, v in reversed(rate) if d <= day), None)
    events = []
    for f in firsts:
        i0 = next((i for i, (d, _) in enumerate(days) if d >= f), None)
        if i0 is None: continue
        b_d, b_c = days[i0]
        pts, rpts, lastr = [], [], None
        for d, c in days[i0:]:
            off = (D(d) - D(b_d)).days
            if off > 366: break
            pts.append([off, round((c / b_c - 1) * 100, 2)])
            r_ = rate_on(d)
            if r_ != lastr: rpts.append([off, r_]); lastr = r_
        if rpts and pts: rpts.append([pts[-1][0], lastr])
        def at(n):
            v = [y for x, y in pts if x <= n]
            return v[-1] if v and pts[-1][0] >= n - 3 else None
        lo = min(pts, key=lambda p: p[1]); hi = max(pts, key=lambda p: p[1])
        now_d, now_c = days[-1]
        events.append({"name": f"{f[:4]} 첫 인상", "d": b_d, "base": rnd(b_c), "rate0": rate_on(b_d), "pts": pts, "rate": rpts,
                       "at": {str(n): at(n) for n in (7, 30, 90, 180, 365)}, "lo": lo, "hi": hi,
                       "now": round((now_c / b_c - 1) * 100, 1), "nowDays": (D(now_d) - D(b_d)).days})
    res = {"at": int(NOW * 1000), "v": 4, "events": events}
    save(out_p, res)
    print("hikes", [e["d"] for e in events])
    return res

# ───────── 💵 채권 페이지: 국채·회사채 금리 + 채권 ETF 가격 (6시간마다) ─────────
BOND_ETF = [("SHY", "미국 단기국채 1~3년", "us"), ("IEF", "미국 중기국채 7~10년", "us"), ("TLT", "미국 장기국채 20년+", "us"),
            ("LQD", "미국 우량 회사채", "us"), ("VCIT", "미국 중기 회사채", "us"), ("HYG", "미국 하이일드(투기등급) 회사채", "us"),
            ("305080.KS", "TIGER 미국채10년선물", "kr"), ("453850.KS", "ACE 미국30년국채액티브(H)", "kr"),
            ("439870.KS", "KODEX 국고채30년액티브", "kr"), ("148070.KS", "국고채10년 ETF", "kr")]
def do_bonds():
    out_p = path("bonds.json"); old = load(out_p, {}) or {}
    if old.get("at") and NOW - old["at"] / 1000 < 6 * 3600 and old.get("v") == 4: return old
    if not FRED_KEY: return old
    import datetime as dt
    start = (dt.date.today() - dt.timedelta(days=10 * 366)).isoformat()   # 추이 그래프용 10년
    def ser(sid):
        j = fred("series/observations", series_id=sid, observation_start=start) or {}
        o = [(x["date"], float(x["value"])) for x in j.get("observations", []) if x["value"] not in (".", "")]
        if not o: return None
        d0, v0 = o[-1]
        ago = lambda days: next((v for d, v in reversed(o) if d <= (dt.date.fromisoformat(d0) - dt.timedelta(days=days)).isoformat()), None)
        wk = {}   # 주마다 마지막 값만 (그래프용)
        for d, v in o: wk[dt.date.fromisoformat(d).isocalendar()[:2]] = [d, round(v, 2)]
        return {"d": d0, "v": round(v0, 2), "m1": ago(30), "y1": ago(365), "h": list(wk.values())}
    res = {"at": int(NOW * 1000), "v": 4,
           "fx": ser("DEXKOUS"),   # 원/달러 환율 (달러채권은 환율도 같이 봐야 함)
           "us": {k: ser(sid) for k, sid in [("3개월", "DGS3MO"), ("2년", "DGS2"), ("10년", "DGS10"), ("30년", "DGS30")]},
           "kr10": ser("IRLTLT01KRM156N"),
           "corp": {k: ser(sid) for k, sid in [("AAA", "BAMLC0A1CAAAEY"), ("AA", "BAMLC0A2CAAEY"), ("A", "BAMLC0A3CAEY"), ("BBB", "BAMLC0A4CBBBEY"), ("하이일드", "BAMLH0A0HYM2EY")]},
           "etf": []}
    for sym, ko, mk in BOND_ETF:
        c = chart(sym, "1y", "1d")
        cl = [x for x in (c or {}).get("c", []) if x]
        if len(cl) < 20: continue
        res["etf"].append({"t": sym, "ko": ko, "mk": mk, "price": rnd(cl[-1]), "y1": round((cl[-1] / cl[0] - 1) * 100, 1)})
    save(out_p, res); print("bonds", len(res["etf"]))
    return res

# ───────── 한국 기준금리(한국은행 금통위) 발표일 ─────────
# 한국은행은 다음 해 일정을 10월쯤 발표함(2027년: 2026-10-29 의결). 발표는 보통 오전 10시 전후, 11시 총재 기자간담회.
BOK = {"rate": 3.25, "asof": "2026-11-26",
       "meetings": ["2026-07-16", "2026-08-27", "2026-10-22", "2026-11-26",
                    "2027-01-14", "2027-02-25", "2027-04-09", "2027-05-27", "2027-07-15", "2027-08-26", "2027-10-15", "2027-11-25"],
       "decisions": {"2026-07-16": 0.25, "2026-08-27": 0.25, "2026-10-22": 0.0, "2026-11-26": 0.25}}
# 한국은행 기준금리 바뀐 날 (한국은행 '기준금리 추이' 표 기준) — 이후 결정은 위 decisions에서 이어 붙임
BOK_HIST = [["2015-06-11", 1.50], ["2016-06-09", 1.25], ["2017-11-30", 1.50], ["2018-11-30", 1.75], ["2019-07-18", 1.50], ["2019-10-16", 1.25],
            ["2020-03-17", 0.75], ["2020-05-28", 0.50], ["2021-08-26", 0.75], ["2021-11-25", 1.00], ["2022-01-14", 1.25], ["2022-04-14", 1.50],
            ["2022-05-26", 1.75], ["2022-07-13", 2.25], ["2022-08-25", 2.50], ["2022-10-12", 3.00], ["2022-11-24", 3.25], ["2023-01-13", 3.50],
            ["2024-10-11", 3.25], ["2024-11-28", 3.00], ["2025-02-25", 2.75], ["2025-05-29", 2.50], ["2026-07-16", 2.75], ["2026-08-27", 3.00],
            ["2026-11-26", 3.25]]
def kr_rate_steps():
    st = [list(x) for x in BOK_HIST]
    for d, c in sorted(BOK["decisions"].items()):
        if d > st[-1][0] and c: st.append([d, round(st[-1][1] + c, 2)])
    return st   # 새 일정·결정이 나오면 여기만 고치면 됨
def do_bok():
    import datetime as dt
    from zoneinfo import ZoneInfo
    ks = day_moves("^KS11")
    meets = []
    for d in BOK["meetings"]:
        at = dt.datetime.fromisoformat(d + "T10:00").replace(tzinfo=ZoneInfo("Asia/Seoul"))
        m = {"d": d, "ms": int(at.timestamp() * 1000)}
        if m["ms"] < NOW * 1000:
            m["chg"] = BOK["decisions"].get(d); m["ks"] = ks.get(d)
        meets.append(m)
    res = {"at": int(NOW * 1000), "rate": BOK["rate"], "asof": BOK["asof"], "meetings": meets}
    save(path("bok.json"), res)
    return res

def do_econ():
    old = load(path("econ.json"), {}) or {}
    full = stale("econ", 3 * 3600) or not old.get("ind") or old.get("v") != 5   # 일정은 매번(20분), FRED 기록은 3시간마다
    up = []
    for wk in ("thisweek", "nextweek"):
        for e in ff_week(wk):
            if e.get("country") != "USD" or e.get("impact") not in ("High", "Medium"): continue
            try: ms = int(__import__("datetime").datetime.fromisoformat(e["date"]).timestamp() * 1000)
            except Exception: continue
            up.append({"t": e.get("title"), "ko": FF_KO.get(e.get("title"), e.get("title")), "at": ms, "imp": e.get("impact"),
                       "fc": e.get("forecast") or "", "pv": e.get("previous") or "", "act": e.get("actual") or "", "nq": FF_NQ.get(e.get("title"), "")})
    # 기준금리 결정(FOMC)은 2주 안이면 Forex Factory에 없어도 일정에 넣음 → 알림도 감
    try:
        fo = do_fomc()
        for m in fo.get("meetings", []):
            if NOW * 1000 - 3 * 86400_000 < m["ms"] < NOW * 1000 + 14 * 86400_000 and not any(e["t"] == "Federal Funds Rate" and abs(e["at"] - m["ms"]) < 86400_000 for e in up):
                r0 = fo.get("rate") or {}
                up.append({"t": "Federal Funds Rate", "ko": FF_KO["Federal Funds Rate"], "at": m["ms"], "imp": "High", "fc": "",
                           "pv": f"{r0.get('hi', 0):.2f}%" if r0.get("hi") else "", "act": "", "nq": FF_NQ["Federal Funds Rate"]})
    except Exception as e: print("fomc fail", e)
    try:   # 한국 기준금리도 2주 안이면 일정·알림에 넣음
        bk = do_bok()
        for m in bk["meetings"]:
            if NOW * 1000 - 3 * 86400_000 < m["ms"] < NOW * 1000 + 14 * 86400_000:
                up.append({"t": "BOK Rate", "ko": "🇰🇷 한국 기준금리 결정 (금통위)", "at": m["ms"], "imp": "High", "fc": "",
                           "pv": f"{bk['rate']:.2f}%", "act": (f"{bk['rate']:.2f}%" if m.get("chg") is not None else ""), "nq": ""})
    except Exception as e: print("bok fail", e)
    up.sort(key=lambda x: x["at"])
    # 이미 발표된 건 Nasdaq 경제 캘린더에서 실제치 붙이기
    days = {}
    for e in up:
        if e["at"] < NOW * 1000 and e["nq"] and not e["act"]:
            d = time.strftime("%Y-%m-%d", time.gmtime(e["at"] / 1000 - 5 * 3600))   # 미국 동부 날짜
            if d not in days: days[d] = nq_on(d, {})
            cands = [ac for ac in days[d].get(e["nq"], []) if ac[0] is not None]
            fcn = nq_num(e["fc"])
            v = min(cands, key=lambda ac: abs((ac[1] if ac[1] is not None else ac[0]) - fcn) if fcn is not None else 0) if cands else None
            if v and v[0] is not None:
                raw = next((x for x in [e["fc"], e["pv"]] if x), "")
                unit = "%" if raw.endswith("%") else "K" if raw.endswith("K") else "M" if raw.endswith("M") else "B" if raw.endswith("B") else ""
                a = v[0] / {"K": 1e3, "M": 1e6, "B": 1e9}.get(unit, 1)
                e["act"] = (f"{a:.1f}" if unit in ("%", "") and abs(a) < 1000 else f"{a:,.0f}") + unit
    print("econ calendar", len(up), "fred key", bool(FRED_KEY))
    if not full:
        save(path("econ.json"), {**old, "up": up}); return
    ind = []
    if FRED_KEY:
        sp, nq = day_moves("^GSPC"), day_moves("^IXIC")
        start = time.strftime("%Y-%m-%d", time.gmtime(NOW - 8 * 365 * 86400))
        rel_cache = {}
        nqc = load(path("nqcal.json"), {}) or {}
        for rid, sid, name, how, unit, desc in ECON:
            try:
                if rid not in rel_cache:
                    j = fred("release/dates", release_id=rid, realtime_start=start, realtime_end="9999-12-31", include_release_dates_with_no_data="true", limit=10000)
                    rel_cache[rid] = sorted({x["date"] for x in (j or {}).get("release_dates", [])})
                dates = rel_cache[rid]
                today = time.strftime("%Y-%m-%d", time.gmtime(NOW))
                past, future = [d for d in dates if d <= today], [d for d in dates if d > today]
                j = fred("series/observations", series_id=sid, observation_start=time.strftime("%Y-%m-%d", time.gmtime(NOW - 10 * 365 * 86400)))
                obs = [(o["date"], float(o["value"])) for o in (j or {}).get("observations", []) if o.get("value") not in (".", None)]
                if len(obs) < 14: continue
                vals = []
                for i, (d, v) in enumerate(obs):
                    if how == "yoy":
                        if i >= 12 and obs[i - 12][1]: vals.append((d, (v / obs[i - 12][1] - 1) * 100))
                    elif how == "mom":
                        if i >= 1 and obs[i - 1][1]: vals.append((d, (v / obs[i - 1][1] - 1) * 100))
                    elif how == "chg":
                        if i >= 1: vals.append((d, v - obs[i - 1][1]))
                    else: vals.append((d, v))
                # 발표일 ↔ 관측치: 각 관측 기간이 끝난 뒤 첫 발표일이 그 수치의 첫 발표 (GDP처럼 같은 분기를 여러 번 고쳐 발표해도 첫 발표만)
                import datetime as _dt
                gap = (_dt.date.fromisoformat(obs[-1][0]) - _dt.date.fromisoformat(obs[-2][0])).days
                def period_end(od):
                    d0 = _dt.date.fromisoformat(od)
                    if gap <= 8: return d0                                  # 주간: 관측일 = 그 주 마지막 날
                    months = 3 if gap > 40 else 1
                    m = d0.month - 1 + months
                    return _dt.date(d0.year + m // 12, m % 12 + 1, 1) - _dt.timedelta(days=1)
                hist = []
                for i in range(len(vals) - 1, 0, -1):
                    od, v = vals[i]; pv = vals[i - 1][1]
                    pe = period_end(od).isoformat()
                    rd = next((d for d in past if d > pe), None)
                    if not rd: continue
                    hist.append({"d": rd, "obs": od, "v": round(v, 3), "pv": round(pv, 3), "sp": round(sp[rd], 2) if rd in sp else None, "nq": round(nq[rd], 2) if rd in nq else None})
                # 예상치(컨센서스)와 첫 발표 실제치 붙이기 — 최근 8년(주간 지표는 2년)
                names = NQ_NAMES.get(sid, [])
                todo = [h for h in hist if h["d"] >= time.strftime("%Y-%m-%d", time.gmtime(NOW - (2 if sid == "ICSA" else 8) * 365 * 86400))]
                with ThreadPoolExecutor(8) as ex: days = list(ex.map(lambda h: nq_on(h["d"], nqc), todo))
                hit = 0
                for h, day in zip(todo, days):
                    scale = 1e-3 if sid == "PAYEMS" else 1          # 고용은 천 명 단위로
                    cands = [ac for n in names for ac in day.get(n, []) if ac[0] is not None]
                    if not cands: continue
                    a, c = min(cands, key=lambda ac: abs(ac[0] * scale - h["v"]))
                    if abs(a * scale - h["v"]) > max(1.0, abs(h["v"]) * 0.5): continue   # 너무 다르면 다른 지표로 보고 버림
                    if a is not None: h["a"] = round(a * scale, 3)
                    if c is not None: h["fc"] = round(c * scale, 3); hit += 1
                print("  consensus", sid, hit, "/", len(todo))
                def stat(rows):
                    m = [x["sp"] for x in rows if x["sp"] is not None]
                    return {"n": len(m), "avg": round(sum(m) / len(m), 2) if m else None, "win": round(sum(1 for x in m if x > 0) / len(m) * 100) if m else None}
                act = lambda x: x.get("a", x["v"])
                withfc = [x for x in hist if x.get("fc") is not None]
                ind.append({"id": sid, "name": name, "unit": unit, "desc": desc, "how": how, "next": future[0] if future else None,
                            "hist": hist[:120], "up": stat([x for x in withfc if act(x) > x["fc"]]), "down": stat([x for x in withfc if act(x) < x["fc"]]),
                            "same": stat([x for x in withfc if act(x) == x["fc"]]), "all": stat(hist)})
                print("econ", sid, len(hist), "next", future[:1], hist[:2])
            except Exception as e: print("econ fail", sid, e)
        save(path("nqcal.json"), nqc)
    save(path("econ.json"), {"at": int(NOW * 1000), "v": 5, "up": up, "ind": ind or old.get("ind", [])}); mark("econ")

# ───────── 신규 상장 (IPO) ─────────
# 큰 신규 상장은 앱·웹앱이 알맞은 섹터에 자동으로 넣어 줌 (사용자가 지우면 다시 안 넣음)
AUTO_ADD_CAP = 10e9          # 시총 100억 달러 이상이면 자동 추가
LIST_MIN_CAP = 1e9           # 목록에는 10억 달러 이상만
KO_NAMES = {"ANT": "앤트로픽 (Claude)", "SPCX": "스페이스X", "OPAI": "오픈AI", "CRWV": "코어위브", "CRCL": "써클", "FIG": "피그마",
            "KLAR": "클라르나", "NBIS": "네비우스", "CBRS": "세레브라스", "DBX": "드롭박스"}
IPO_SECTOR_RULES = [("레버리지·인버스 ETF", r"2x|3x|leveraged|inverse"), ("양자컴퓨팅", r"quantum"), ("사이버보안", r"security|cyber"),
    ("AI 소프트웨어", r"artificial intelligence|\bai\b|large language|machine learning|software"),
    ("AI·반도체", r"semiconductor"), ("AI 인프라·데이터센터", r"data cent|cloud infrastructure|gpu cloud|computer hardware"),
    ("생명과학", r"biotech|drug|pharma|medical|diagnostic|health"), ("우주항공", r"\bspace|satellite|launch vehicle"),
    ("방산·드론", r"aerospace|defense|drone"), ("원자력·전력", r"utilit|uranium|nuclear|electrical equipment|power producer"),
    ("클린에너지·ESS", r"solar|renewable|battery|batteries|hydrogen"), ("로봇·자율주행", r"robot|automation|autonomous|auto manufacturers"),
    ("화장품·뷰티", r"personal products|cosmetic|beauty"), ("핀테크·디지털자산", r"credit services|capital markets|crypto|fintech|payment|stablecoin|financial data")]

def ipo_sector(sym, name):
    r = get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(sym)}?modules=assetProfile" + cq())
    ap = {}
    try: ap = r.json()["quoteSummary"]["result"][0].get("assetProfile") or {}
    except Exception: pass
    head = f"{ap.get('sector', '')} {ap.get('industry', '')} {name}".lower()
    body = (ap.get("longBusinessSummary") or "")[:600].lower()
    for text in (head, head + " " + body):
        for sec, pat in IPO_SECTOR_RULES:
            if re.search(pat, text): return sec, f"{ap.get('sector', '')} · {ap.get('industry', '')}".strip(" ·")
    return "", f"{ap.get('sector', '')} · {ap.get('industry', '')}".strip(" ·")

def nasdaq_ipos():
    hdr = {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
    priced, upcoming = [], []
    t = time.gmtime(NOW)
    months = [(t.tm_year, t.tm_mon - i) for i in range(4)]
    months = [(y - 1, m + 12) if m <= 0 else (y, m) for y, m in months]
    for y, m in months:
        r = get(f"https://api.nasdaq.com/api/ipo/calendar?date={y}-{m:02d}", headers=hdr)
        try: d = r.json()["data"]
        except Exception: continue
        for row in ((d.get("priced") or {}).get("rows") or []):
            priced.append({"sym": row.get("proposedTickerSymbol"), "name": row.get("companyName"), "date": row.get("pricedDate"),
                           "ipoPrice": num(row.get("proposedSharePrice")), "deal": row.get("dollarValueOfSharesOffered"), "exch": row.get("proposedExchange")})
        if (y, m) == months[0]:
            for row in (((d.get("upcoming") or {}).get("upcomingTable") or {}).get("rows") or []):
                upcoming.append({"sym": row.get("proposedTickerSymbol"), "name": row.get("companyName"), "date": row.get("expectedPriceDate"),
                                 "range": row.get("proposedSharePrice"), "deal": row.get("dollarValueOfSharesOffered"), "exch": row.get("proposedExchange")})
    return priced, upcoming

def stockanalysis_ipos():
    r = get("https://stockanalysis.com/ipos/")
    if not r or r.status_code != 200: return []
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S):
        m = re.search(r'href="/stocks/([a-z0-9.\-]+)/"', tr)
        cells = [wclean(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if m and len(cells) >= 4:
            out.append({"sym": m.group(1).upper(), "name": cells[2], "date": cells[0], "ipoPrice": num(cells[3].replace("$", ""))})
    return out

def to_ms(d):
    for fmt in ("%m/%d/%Y", "%b %d, %Y", "%Y-%m-%d"):
        try: return int(time.mktime(time.strptime(d.strip(), fmt)) * 1000)
        except Exception: pass
    return 0

def do_ipo():
    old = load(path("ipo.json"), {}) or {}
    if not stale("ipo", 3 * 3600) and old.get("list") is not None and all(x.get("rv") == 2 for x in old["list"]): return old
    priced, upcoming = nasdaq_ipos()
    src = "Nasdaq"
    if not priced: priced, src = stockanalysis_ipos(), "stockanalysis.com"
    print("ipo source", src, len(priced), "upcoming", len(upcoming))
    since = NOW * 1000 - 120 * 86400_000
    seen, rows = set(), []
    for p in priced:
        sym = (p.get("sym") or "").strip().upper().replace(".", "-")
        ms = to_ms(p.get("date") or "")
        if not sym or sym in seen or (ms and ms < since) or re.search(r"spac|acquisition corp|blank check", (p.get("name") or "").lower()): continue
        seen.add(sym); p["sym"] = sym; p["ms"] = ms; rows.append(p)
    qs = quotes([p["sym"] for p in rows]) if rows else {}
    prev = {x["sym"]: x for x in old.get("list", [])}
    out = []
    for p in rows:
        q = qs.get(p["sym"]) or {}
        cap = q.get("cap") or 0
        if cap < LIST_MIN_CAP: continue
        sec, ind = (prev[p["sym"]].get("sector", ""), prev[p["sym"]].get("ind", "")) if p["sym"] in prev and prev[p["sym"]].get("ind") and prev[p["sym"]].get("rv") == 2 else ipo_sector(p["sym"], p.get("name") or "")
        price = q.get("price")
        out.append({"sym": p["sym"], "name": q.get("name") or p.get("name"), "ko": KO_NAMES.get(p["sym"], q.get("name") or p.get("name")), "date": p["ms"],
                    "ipoPrice": p.get("ipoPrice"), "price": price, "pct": q.get("pct"), "cap": cap, "sector": sec, "ind": ind,
                    "sinceIpo": (price / p["ipoPrice"] - 1) * 100 if price and p.get("ipoPrice") else None, "auto": cap >= AUTO_ADD_CAP, "rv": 2})
    out.sort(key=lambda x: -x["cap"])
    spac = lambda n: re.search(r"spac|acquisition corp|blank check", (n or "").lower())
    up = [u for u in upcoming if u.get("sym") and not spac(u.get("name"))][:20]
    res = {"at": int(NOW * 1000), "src": src, "list": out[:40], "upcoming": up, "autoCap": AUTO_ADD_CAP}
    save(path("ipo.json"), res); mark("ipo")
    print("ipo", len(out), [x["sym"] for x in out[:8]])
    return res

# ───────── 종목 발굴 ─────────
def tickers_in(text):
    out = []
    for m in re.finditer(r"(?:NASDAQ|NYSE|Nasdaq|NYSEMKT|AMEX)\s*:\s*([A-Z]{1,5}(?:\.[A-Z])?)", text): out.append(m.group(1))
    for m in re.finditer(r"\(([A-Z]{1,5})\)", text): out.append(m.group(1))
    bad = {"A", "I", "AI", "CEO", "ETF", "IPO", "EPS", "US", "USA", "FDA", "GDP", "SEC"}
    res = []
    for t in out:
        t = t.replace(".", "-")
        if t not in bad and t not in res: res.append(t)
    return res[:6]
def disc_quote(q):
    return {"sym": q.get("symbol"), "name": q.get("longName") or q.get("shortName") or q.get("symbol"), "price": q.get("regularMarketPrice") or 0,
            "pct": q.get("regularMarketChangePercent") or 0, "cap": q.get("marketCap") or 0, "pe": q.get("trailingPE")}

# ───────── 미너비니 X 글 (X 공식 API, 유료: 글 1개 읽을 때 $0.005) ─────────
# 돈을 아끼려고: ① 받은 글은 history/x/ 에 영구 저장(main 브랜치 커밋) → 같은 글을 다시 읽지 않음
#               ② since_id 로 '새 글만' 요청 → 새 글이 없으면 0원
#               ③ 답글·리트윗은 X 쪽에서 빼고 보냄(과금 안 됨)  ④ 한 달 상한(X_MONTH_CAP개)을 넘으면 멈춤
X_USER = "markminervini"
X_DIR = "history/x"
X_MONTH_CAP = int(os.environ.get("X_MONTH_CAP", "300"))   # 300개 = 약 $1.5

RISK_WORDS = r"danger|risk|short|hedge|lower lows?|downside|correction|bear|sell|selling|caution|careful|not out of the woods|obstacle|weak|broken|stop|defensive|cash|distribution|decline|prove itself|work to do|oversold"
GOOD_WORDS = r"breakout|breaking out|follow-through|constructive|healthy|favorable|bull|long exposure|buy|buying|strong|strength|leadership|setups?|traction|bottom(ed)?|uptrend|confirmation|green light"

# 홍보 글(강의·도구·가입 권유): X에서 받을 때부터 빼고(돈 안 나감), 혹시 섞여 오면 화면·판정에서 숨김
X_PROMO_PHRASES = ["access my tools", "contact us", "learn more", "concierge", "sign up", "workshop", "most powerful tool",
                   "free trial", "enroll", "register now", "real-time guidance", "take your trading to", "join us", "promo code"]
X_PROMO = re.compile("|".join(re.escape(x) for x in X_PROMO_PHRASES) + r"|minervini\.com|mpa ?training|master trader program", re.I)
# 같이 빼고 받는 강한 홍보 문구(검색어에 넣어 X가 아예 안 보냄 → 요금 0)
X_PROMO_EXTRA = ["join now", "membership", "investing championships", "proprietary ai", "talk to a real person", "no more guessing", "stay sharp",
                 "register today", "join my", "come to us"]
X_PROMO = re.compile("|".join(re.escape(x) for x in X_PROMO_PHRASES + X_PROMO_EXTRA) +
                     r"|minervini\.com|mpa ?training|master trader program|vcp (setups|patterns) (instantly|at the touch)|learn (a time-tested strategy )?from (one|a proven)|start today|minervini ?markets ?360|never too late to be the", re.I)
# 시장과 관계있는 글: 지수·추세·포지션·업종·종목($티커)·거시 지표 이야기
X_MARKET = re.compile(r"\$[A-Z]{1,5}\b|\b(markets?|index(es)?|indices|s&p|nasdaq|dow|rally|bear|bull|correction|pull(ing)? ?back|breakouts?|longs?|shorts?|positions?|exposure|bought|sold|buy(ing)?|sell(ing)?|stocks?|semis?|semiconductors?|sectors?|earnings|follow[- ]through|bottom(ed|ing)?|top(ped|ping)?|cyclical|oversold|overbought|hedg(e|ed|ing)|cash|leaders(hip)?|economy|fed|rates?|inflation|recession|cpi|gold|silver|oil|bitcoin|crypto|cyber ?security|volatility|vix)\b", re.I)
# 시장 이야기가 아닌 잡담: 댓글 다툼·명언·옛 트레이더 논쟁·자랑
X_CHAT = re.compile(r"comment on my post|armchair|pundits?|with all do respect|greatest traders|livermore|oldie but a goodie|best explanation of my|you can't see what i see|keep an open mind|wisest man|horse race|business of speculation|greatest invention|printing press|collection of books", re.I)

def x_is_promo(text): return bool(X_PROMO.search(text or ""))

def x_kind(p):
    """market(시장 관련 → 알림·목록) / promo(홍보) / chat(잡담) — 뒤의 둘은 '관련 없는 글'로 접어 둠"""
    t = p.get("text") or ""
    if not t.strip(): return "market" if (p.get("ko") or "").strip() else "chat"   # 사진만 있는 글은 한국어 요약이 있을 때만
    if x_is_promo(t): return "promo"
    if X_CHAT.search(t) and not re.search(r"\$[A-Z]{1,5}\b", t): return "chat"
    return "market" if X_MARKET.search(t) else "chat"

def x_verdict(text):
    t = text.lower()
    r = len(re.findall(RISK_WORDS, t)); g = len(re.findall(GOOD_WORDS, t))
    if r >= g + 2 or (r and not g): return "risk"
    if g >= r + 2 or (g and not r): return "ok"
    return "mid"

def ko_translate(text):
    """무료 구글 번역(키 없음). 실패하면 빈 문자열"""
    try:
        r = S.get("https://translate.googleapis.com/translate_a/single", timeout=20,
                  params={"client": "gtx", "sl": "en", "tl": "ko", "dt": "t", "q": text[:4500]})
        return "".join(x[0] for x in r.json()[0] if x and x[0])
    except Exception: return ""

# 글에서 언급한 것 → 누르면 갈 곳 (s: 종목, p: 앱 화면, sec: 내 섹터 이름에 들어갈 단어)
X_TAGS = [
    (r"\bQQQ\b|nasdaq|나스닥", {"k": "나스닥 (QQQ)", "s": "QQQ"}),
    (r"\bSPY\b|S&P ?500|S&P", {"k": "S&P 500 (SPY)", "s": "SPY"}),
    (r"\bIWM\b|russell|러셀|small[- ]caps?|소형주", {"k": "소형주 (IWM)", "s": "IWM"}),
    (r"\bgold\b|\bGLD\b|금값|금 가격|금 ETF", {"k": "금 (GLD)", "s": "GLD"}),
    (r"\bsilver\b|\bSLV\b|은값|은 가격", {"k": "은 (SLV)", "s": "SLV"}),
    (r"\boil\b|crude|유가|원유", {"k": "원유 (USO)", "s": "USO"}),
    (r"bitcoin|\bBTC\b|비트코인", {"k": "비트코인", "s": "BTC-USD"}),
    (r"long[- ]term (rates|yields)|treasury|bond yields?|10-year|장기 ?금리|국채|채권", {"k": "장기 금리 (TLT)", "s": "TLT"}),
    (r"\bCPI\b|inflation|물가|인플레", {"k": "소비자물가 (CPI)", "p": "econ"}),
    (r"\bfed\b|fomc|powell|interest rates?|rate (hike|cut)s?|연준|금리", {"k": "연준·금리", "p": "econ"}),
    (r"payrolls?|jobs report|unemployment|고용|실업", {"k": "고용 지표", "p": "econ"}),
    (r"\bVIX\b|sentiment|fear|공포|분위기|심리", {"k": "공포·탐욕 (VIX)", "p": "signals"}),
    (r"data ?cent(er|re)s?|데이터센터", {"k": "AI 데이터센터", "sec": ["데이터센터", "AI 인프라", "전력", "반도체", "AI"]}),
    (r"semiconductor|chips?\b|반도체", {"k": "반도체", "sec": ["반도체"]}),
    (r"\bAI\b|artificial intelligence|인공지능", {"k": "AI", "sec": ["AI"]}),
    (r"nuclear|원전|원자력", {"k": "원자력", "sec": ["원자력", "원전", "에너지"]}),
    (r"quantum|양자", {"k": "양자", "sec": ["양자"]}),
]
X_NOT_TICKER = {"AI", "CEO", "FED", "CPI", "GDP", "USA", "US", "ETF", "IPO", "FOMC", "SPX"}

def x_tags(p):
    t = (p.get("text") or "") + "\n" + (p.get("ko") or "")
    out, seen = [], set()
    for sym in re.findall(r"\$([A-Z]{1,5})\b", p.get("text") or ""):
        if sym not in seen and sym not in X_NOT_TICKER: seen.add(sym); out.append({"k": "$" + sym, "s": sym})
    for pat, tag in X_TAGS:
        key = tag.get("s") or tag["k"]
        if key in seen: continue
        if re.search(pat, t, re.I):
            seen.add(key); out.append(tag)
    return out[:8]

def x_mentioned_syms():
    st = load(os.path.join("history/x", "markminervini.json"), None) or {}
    return sorted({t["s"] for p in st.get("posts", [])[:40] for t in x_tags(p) if t.get("s") and not t["s"].endswith("-USD")})

def do_x():
    os.makedirs(X_DIR, exist_ok=True)
    fp = os.path.join(X_DIR, X_USER + ".json")
    st = load(fp, None) or {"user": X_USER, "id": "", "posts": [], "usage": {}}
    tok = os.environ.get("X_BEARER_TOKEN", "").strip()
    month = time.strftime("%Y-%m", time.gmtime(NOW))
    use = st.setdefault("usage", {}).setdefault(month, {"reads": 0, "calls": 0})
    st["capped"] = use["reads"] >= X_MONTH_CAP
    if tok and not st["capped"]:
        h = {"Authorization": "Bearer " + tok}
        try:
            if not st.get("id"):   # 계정 번호는 한 번만 조회($0.01)해서 저장
                r = S.get(f"https://api.x.com/2/users/by/username/{X_USER}", headers=h, timeout=20)
                print("x user", r.status_code); st["id"] = (r.json().get("data") or {}).get("id", "")
                use["calls"] += 1
            if st.get("id"):
                ids = [x["id"] for x in st["posts"] if x.get("id", "").isdigit()]
                since = max(ids, key=int) if ids else None
                left = max(10, X_MONTH_CAP - use["reads"])
                # ① 검색으로 받기: 홍보 문구가 든 글은 X가 아예 안 보냄 → 그만큼 요금도 안 나감
                q = f"from:{X_USER} -is:retweet -is:reply " + " ".join(f'-"{x}"' if " " in x else f"-{x}" for x in X_PROMO_PHRASES + X_PROMO_EXTRA)
                params = {"query": q, "tweet.fields": "created_at,note_tweet", "max_results": str(min(100, left))}
                if since: params["since_id"] = since
                else: params["max_results"] = "10"
                r = S.get("https://api.x.com/2/tweets/search/recent", headers=h, params=params, timeout=20)
                use["calls"] += 1
                if r.status_code != 200:   # 검색이 안 되면(예: 마지막 글이 7일보다 오래됨) 예전 방식으로
                    print("x search", r.status_code, r.text[:200])
                    params = {"exclude": "replies,retweets", "tweet.fields": "created_at,note_tweet", "max_results": str(min(100, max(5, left)))}
                    if since: params["since_id"] = since
                    else: params["max_results"] = "10"
                    r = S.get(f"https://api.x.com/2/users/{st['id']}/tweets", headers=h, params=params, timeout=20)
                    use["calls"] += 1
                print("x tweets", r.status_code, r.text[:200] if r.status_code != 200 else "")
                data = (r.json().get("data") or []) if r.status_code == 200 else []
                use["reads"] += len(data)
                have = set(ids)
                for tw in reversed(data):
                    if tw["id"] in have: continue
                    text = (tw.get("note_tweet") or {}).get("text") or tw.get("text", "")
                    text = re.sub(r"\s*https://t\.co/\w+$", "", text).strip()
                    ms = (int(tw["id"]) >> 22) + 1288834974657   # 글 번호에 작성 시각이 들어 있음
                    st["posts"].insert(0, {"id": tw["id"], "at": ms, "text": text, "ko": ko_translate(text), "v": x_verdict(text),
                                           "url": f"https://x.com/{X_USER}/status/{tw['id']}"})
                st["capped"] = use["reads"] >= X_MONTH_CAP
        except Exception as e: print("x fail", e)
    st["posts"].sort(key=lambda x: -x["at"])
    for p in st["posts"]:   # 저장된 글로 다시 계산 (X는 다시 안 부름)
        p["tags"] = x_tags(p); p["kind"] = x_kind(p)
        p["promo"] = p["kind"] != "market"   # 예전 앱도 이 값으로 숨김·알림 제외
    st["at"] = int(NOW * 1000); st["hasKey"] = bool(tok); st["cap"] = X_MONTH_CAP
    save(fp, st)
    save(path("x.json"), {k: v for k, v in st.items()})

def main():
    cat = load("web/catalog.json", [])
    static = load("web/static.json", {})
    stocks = {}
    for s in cat:
        for st in s["stocks"]: stocks.setdefault(st["t"], st)
    crowd_syms = [x["sym"] for x in static.get("crowd", {}).get("top", [])]
    crumb()
    # 신규 상장: 큰 종목은 다른 종목처럼 차트·지표·뉴스도 미리 받아 둠
    try:
        ipo = do_ipo()
        for x in ipo.get("list", []):
            if x["sym"] not in stocks: stocks[x["sym"]] = {"t": x["sym"], "ko": x["ko"], "etf": False}
    except Exception as e: print("ipo fail", e)
    # 미너비니가 언급한 종목(QQQ·GLD 등)도 차트·지표를 미리 받아 둠 → 웹앱에서 눌러도 바로 보이게
    try:
        for sym in x_mentioned_syms():
            if sym not in stocks: stocks[sym] = {"t": sym, "ko": sym, "etf": sym in ("QQQ", "SPY", "IWM", "GLD", "SLV", "USO", "TLT")}
    except Exception as e: print("x syms fail", e)
    try:
        fill = do_fill(cat)
        for lst in fill.get("sectors", {}).values():
            for x in lst:
                if x["t"] not in stocks: stocks[x["t"]] = {"t": x["t"], "ko": x["ko"], "etf": False}
    except Exception as e: print("fill fail", e)
    syms = list(stocks)
    chart_syms = list(dict.fromkeys(syms + crowd_syms))
    print("crumb", bool(CRUMB), "tickers", len(syms))

    # 1) 시세 (매번)
    q = quotes(list(dict.fromkeys(chart_syms + INDEX_SYMS)))
    rate = (q.get("KRW=X") or {}).get("price") or (load(path("quotes.json"), {}) or {}).get("rate") or 1400
    save(path("quotes.json"), {"at": int(NOW * 1000), "rate": rate, "q": q})
    print("quotes", len(q), "rate", rate)

    # 2) 차트
    def do_chart(sym):
        try: _do_chart(sym)
        except Exception as e: print("chart fail", sym, e)
    def _do_chart(sym):
        f = fname(sym)
        c = chart(sym, "5d", "15m")
        if c: save(path("c", f + ".i.json"), c)
        if stale("d:" + sym, 3 * 3600) or not os.path.exists(path("c", f + ".d.json")):
            c = chart(sym, "2y", "1d")
            if c: save(path("c", f + ".d.json"), c); mark("d:" + sym)
        if stale("w:" + sym, 20 * 3600) or not os.path.exists(path("c", f + ".w.json")):
            c = chart(sym, "10y", "1wk")
            if c: save(path("c", f + ".w.json"), c); mark("w:" + sym)
    with ThreadPoolExecutor(6) as ex: list(ex.map(do_chart, chart_syms + ["^GSPC", "^IXIC", "^KS11", "^VIX", "^DJI", "^KQ11"]))
    # 목록용 미니 차트·1개월 수익률: 최근 1개월 일봉 종가 (안드로이드 목록과 같은 기준)
    for sym in chart_syms:
        d = load(path("c", fname(sym) + ".d.json"))
        if d and d.get("t") and sym in q:
            cut = NOW - 31 * 86400
            sp = [c for t, c in zip(d["t"], d["c"]) if t >= cut]
            if q[sym].get("price") and sp: sp[-1] = q[sym]["price"]
            q[sym]["sp"] = sp
    save(path("quotes.json"), {"at": int(NOW * 1000), "rate": rate, "q": q})
    print("charts done")

    # 3) 지표 (12시간마다) + 한국 ETF 구성 종목 + 연도별 추이 (하루 1번)
    metrics = load(path("metrics.json"), {}) or {}
    def do_sum(sym):
        try: _do_sum(sym)
        except Exception as e: print("summary fail", sym, e)
    def _do_sum(sym):
        st = stocks[sym]; f = fname(sym)
        old = load(path("s", f + ".json"))
        if stale("s:" + sym, 12 * 3600) or not (old and "stats" in old):
            sm = summary(sym, st.get("etf"), rate, (q.get(sym) or {}).get("price") or 0)
            if sm:
                if st.get("etf") and not sm["holdings"] and is_kr(sym):
                    items, src = kr_etf_holdings(sym)
                    if items: sm["holdings"] = items; sm["holdSrc"] = src
                save(path("s", f + ".json"), sm); mark("s:" + sym)
                metrics[sym] = {**sm["raw"], "_ind": sm.get("industry", "")}
        elif sym not in metrics and old and "raw" in old:
            metrics[sym] = {**old["raw"], "_ind": old.get("industry", "")}
        if not st.get("etf") and (stale("vh:" + sym, 24 * 3600) or not os.path.exists(path("vh", f + ".json"))):
            save(path("vh", f + ".json"), valuation_history(sym)); mark("vh:" + sym)
    with ThreadPoolExecutor(4) as ex: list(ex.map(do_sum, syms))
    print("summaries done")

    # 4) 뉴스 (2시간마다) + 최근 48시간 뉴스 건수 ('뉴스 많은 순' 정렬용)
    def do_news(sym):
        try: _do_news(sym)
        except Exception as e: print("news fail", sym, e)
    def _do_news(sym):
        f = fname(sym)
        if stale("n:" + sym, 2 * 3600) or not os.path.exists(path("n", f + ".json")):
            st = stocks[sym]
            save(path("n", f + ".json"), {"ko": news_korean(st), "en": [] if is_kr(sym) else news_english(sym), "an": news_analysis(st)})
            mark("n:" + sym)
        n = load(path("n", f + ".json"), {}) or {}
        since = NOW * 1000 - 48 * 3600_000
        metrics.setdefault(sym, {})["news48"] = sum(1 for x in (n.get("ko", []) + n.get("en", [])) if x.get("time", 0) >= since)
    with ThreadPoolExecutor(4) as ex: list(ex.map(do_news, syms))
    save(path("metrics.json"), metrics)
    print("news done")

    # 5) 백테스트용 전체 기간 (하루 1번)
    for sym in HIST_SYMS:
        if stale("h:" + sym, 20 * 3600) or not os.path.exists(path("h", fname(sym) + ".json")):
            c = chart(sym, "max", "1d")
            if c: save(path("h", fname(sym) + ".json"), c); mark("h:" + sym)

    # 6) CNN 공포·탐욕
    hdr = {"User-Agent": UA, "Referer": "https://edition.cnn.com/", "Origin": "https://edition.cnn.com", "Accept": "application/json, text/plain, */*"}
    r = get("https://production.dataviz.cnn.io/index/fearandgreed/graphdata", headers=hdr)
    if r and r.status_code == 200:
        try:
            j = r.json(); j.pop("fear_and_greed_historical", None); save(path("fg.json"), j); print("cnn ok")
        except Exception: pass
    if stale("fgh", 20 * 3600):
        r = get("https://production.dataviz.cnn.io/index/fearandgreed/graphdata/2011-01-01", headers=hdr)
        if r and r.status_code == 200:
            try:
                d = r.json().get("fear_and_greed_historical", {}).get("data", [])
                save(path("fgh.json"), [[int(p["x"]), round(p["y"], 1)] for p in d]); mark("fgh")
            except Exception: pass

    # 7) S&P 500 (목록 하루 1번, 시총 3시간마다)
    try: do_sp500()
    except Exception as e: print('sp500 fail', e)
    try: do_disc(static)
    except Exception as e: print('disc fail', e)
    try: do_hub(static)
    except Exception as e: print('hub fail', e)
    try: do_ind(stocks)
    except Exception as e: print("ind fail", e)
    try: do_flows(stocks)
    except Exception as e: print("flows fail", e)
    try: do_inst13f([s for s, st in stocks.items() if not st.get("etf") and not is_kr(s) and not s.startswith("^")])
    except Exception as e: print("13f fail", e)
    try: do_fund2(stocks)
    except Exception as e: print("fund2 fail", e)
    try: do_dcf(stocks, q)
    except Exception as e: print("dcf fail", e)
    try: do_signals(stocks, q)
    except Exception as e: print('signals fail', e)
    try: do_bonds()
    except Exception as e: print("bonds fail", e)
    try: do_hikes()
    except Exception as e: print("hikes fail", e)
    try: do_econ()
    except Exception as e: print('econ fail', e)
    # 미너비니 X 글 기능 끔 — X API(유료) 호출 안 함. 다시 켜려면 아래 두 줄 주석을 풀면 됨 (받아 둔 글은 history/x에 그대로 있음)
    # try: do_x()
    # except Exception as e: print('x fail', e)

    meta["updatedAt"] = int(NOW * 1000)
    save(path("meta.json"), meta)
    print("done in", int(time.time() - NOW), "s")

def do_sp500():
    sp = load(path("sp500.json"), None)
    if stale("sp", 20 * 3600) or not sp:
        got = sp500()
        if got: sp = {"m": got[0], "c": got[1], "q": (sp or {}).get("q", {})}; mark("sp")
    if sp and (stale("spq", 3 * 3600) or not sp.get("q")):
        qs = quotes([m[0] for m in sp["m"]])
        sp["q"] = {k: [v.get("cap"), v.get("price"), v.get("pct")] for k, v in qs.items()}; sp["qat"] = int(NOW * 1000); mark("spq")
    if sp: save(path("sp500.json"), sp)
    print("sp500", len(sp["m"]) if sp else 0)

def do_disc(static):
    # 8) 종목 발굴 (30분마다)
    if stale("disc", 30 * 60):
        disc = {"at": int(NOW * 1000)}
        r = get("https://query1.finance.yahoo.com/v1/finance/trending/US?count=25")
        try:
            ts = [x["symbol"] for x in r.json()["finance"]["result"][0]["quotes"]]
            ts = [t for t in ts if t and "=" not in t and "^" not in t and ("-" not in t or t.endswith("-B"))]
            tq = quotes(ts)
            disc["trend"] = [{"sym": t, "name": tq[t].get("name") or tq[t].get("sname"), "price": tq[t].get("price"), "pct": tq[t].get("pct"), "cap": tq[t].get("cap")} for t in ts if t in tq]
        except Exception: disc["trend"] = []
        disc["scr"] = {}
        for sid, _, _ in static.get("screens", []):
            r = get(f"https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved?scrIds={sid}&count=25" + cq())
            try: disc["scr"][sid] = [disc_quote(x) for x in r.json()["finance"]["result"][0]["quotes"] if x.get("symbol") and "=" not in x["symbol"]]
            except Exception: disc["scr"][sid] = []
        disc["feeds"] = []
        cnt, srcs, titles = {}, {}, {}
        for label, qq, _ in static.get("expertFeeds", []):
            items = gnews(qq, True)
            for n in items: n["tickers"] = tickers_in(n["title"] + " " + n.get("desc", ""))
            disc["feeds"].append(items)
            for n in items:
                for t in n["tickers"]:
                    cnt[t] = cnt.get(t, 0) + 1; srcs.setdefault(t, []); titles.setdefault(t, [])
                    if label not in srcs[t]: srcs[t].append(label)
                    if len(titles[t]) < 2: titles[t].append(n["title"])
        rank = sorted(cnt, key=lambda t: (-len(srcs[t]), -cnt[t]))[:25]
        rq = quotes(rank)
        disc["rank"] = [{"sym": t, "count": cnt[t], "sources": srcs[t], "name": (rq[t].get("name") or rq[t].get("sname")), "price": rq[t].get("price"),
                         "pct": rq[t].get("pct"), "cap": rq[t].get("cap")} for t in rank if t in rq]
        save(path("disc.json"), disc); mark("disc")

def do_hub(static):
    # 9) 뉴스 모아보기 (30분마다)
    if stale("hub", 30 * 60):
        hub = {"at": int(NOW * 1000)}
        def merged(jobs):
            allv = []
            for tag, items in jobs: allv += [dict(n, tag=tag) for n in items]
            seen, out = set(), []
            for n in sorted(allv, key=lambda x: -x["time"]):
                k = n["title"][:40]
                if k not in seen: seen.add(k); out.append(n)
            return out[:80]
        hub["us"] = merged([("미국 증시", gnews("뉴욕증시 OR 미국증시")), ("나스닥", gnews("나스닥 마감")), ("연준", gnews("연준 금리"))])
        hub["kr"] = merged([("코스피", gnews("코스피 마감")), ("코스닥", gnews("코스닥 마감")), ("환율", gnews("원달러 환율"))])
        hub["kw"] = {k: gnews(f'"{k}"') for k in ["박주근의 기업분석", "기업분석 심층"]}
        hub["crowd"] = {q2: gnews(q2) for _, q2 in static.get("crowd", {}).get("newsQueries", [])}
        save(path("hub.json"), hub); mark("hub")

if __name__ == "__main__":
    main()
