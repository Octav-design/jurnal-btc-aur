"""Umple workspace-ul Notion "Jurnal BTC/Aur" cu stiri, rezerve de aur si trenduri crypto.

Ruleaza la fiecare ora din GitHub Actions. Variabile de mediu:
  NOTION_TOKEN        - cheia integrarii Notion (obligatoriu)
  NOTION_PARENT_PAGE  - ID-ul paginii principale din Notion (obligatoriu)
  WIDGET_URL          - adresa site-ului cu widget-uri (ex. https://user.github.io/jurnal-btc-aur)
  COINGECKO_API_KEY   - cheia Demo CoinGecko (optional, recomandat)
  FORCE_RESERVES=1    - reincarca rezervele de aur la aceasta rulare

La prima rulare scriptul creeaza singur cele 4 pagini si bazele de date.
"""

import datetime as dt
import os
import re
import sys
import time
import traceback
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import feedparser
import requests

NOTION_VERSION = "2022-06-28"
TOKEN = os.environ.get("NOTION_TOKEN", "").strip()
PARENT = re.sub(r"[^0-9a-f]", "", os.environ.get("NOTION_PARENT_PAGE", "").lower())[-32:]
WIDGET_URL = os.environ.get("WIDGET_URL", "").rstrip("/")
CG_KEY = os.environ.get("COINGECKO_API_KEY", "").strip()
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-flash-lite-latest"

NEWS_KEEP_DAYS = 7          # stirile mai vechi se arhiveaza
MAX_PER_FEED = 8            # cate stiri noi luam din fiecare sursa la o rulare
TREND_TOP = 40              # cate monede pastram in tabelul de trenduri
PENDING = "⏳ Rezumatul cu ideile esențiale apare în cel mult o oră."
FAIL_TEXT = "Articolul nu a putut fi citit automat"
SUMMARY_BUDGET = int(os.environ.get("SUMMARY_BUDGET") or 40)         # cate rezumate AI facem la o rulare (planul gratuit Gemini)
RESERVES_TOP = 40           # cate tari in tabelul de rezerve
UA = {"User-Agent": "jurnal-btc-aur/1.0 (+github actions)"}


def gnews(query, lang="en"):
    """Flux RSS Google News pentru o cautare, ultimele 24h."""
    q = quote_plus(f"{query} when:1d")
    if lang == "ro":
        return f"https://news.google.com/rss/search?q={q}&hl=ro&gl=RO&ceid=RO:ro"
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


# Categorie -> lista de fluxuri RSS. Editeaza liber.
ECON_FEEDS = {
    "Piețe": [gnews("stock market")],
    "Bănci centrale și dobânzi": [gnews("Federal Reserve OR ECB interest rates")],
    "Inflație": [gnews("inflation CPI")],
    "Energie": [gnews("oil prices OR natural gas prices")],
    "Muncă și creștere": [gnews("jobs report OR GDP growth")],
    "România": [gnews("economie OR BNR OR inflație OR buget", lang="ro")],
}
CRYPTO_FEEDS = {
    "Bitcoin": [gnews("bitcoin")],
    "Crypto majore": [gnews("ethereum OR solana OR XRP")],
    "Cointelegraph": ["https://cointelegraph.com/rss"],
    "CoinDesk": ["https://www.coindesk.com/arc/outboundfeeds/rss/"],
    "Decrypt": ["https://decrypt.co/feed"],
}
GOLD_FEEDS = {
    "Prețul aurului": [gnews("gold price")],
    "Bănci centrale și aur": [gnews("central bank gold buying OR gold reserves")],
    "Aur în România": [gnews("prețul aurului", lang="ro")],
}

# ---------------------------------------------------------------- Notion API

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {TOKEN}",
    "Notion-Version": NOTION_VERSION,
    "Content-Type": "application/json",
})


def notion(method, path, body=None):
    url = f"https://api.notion.com/v1/{path}"
    for attempt in range(5):
        r = session.request(method, url, json=body, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(float(r.headers.get("Retry-After", 2 + attempt * 2)))
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Notion {method} {path}: {r.status_code} {r.text[:400]}")
        time.sleep(0.35)  # limita Notion: ~3 cereri/secunda
        return r.json()
    raise RuntimeError(f"Notion {method} {path}: prea multe reincercari")


def children(block_id):
    out, cursor = [], None
    while True:
        q = f"?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
        res = notion("GET", f"blocks/{block_id}/children{q}")
        out += res["results"]
        if not res.get("has_more"):
            return out
        cursor = res["next_cursor"]


def query_all(db_id, body=None, limit=None):
    body = dict(body or {})
    out = []
    while True:
        body["page_size"] = 100
        res = notion("POST", f"databases/{db_id}/query", body)
        out += res["results"]
        if not res.get("has_more") or (limit and len(out) >= limit):
            return out
        body["start_cursor"] = res["next_cursor"]


def txt(s):
    return [{"type": "text", "text": {"content": str(s)[:1900]}}]


def ensure_page(parent_id, title, emoji, intro):
    for b in children(parent_id):
        if b["type"] == "child_page" and b["child_page"]["title"] == title:
            return b["id"], False
    page = notion("POST", "pages", {
        "parent": {"page_id": parent_id},
        "icon": {"type": "emoji", "emoji": emoji},
        "properties": {"title": {"title": txt(title)}},
        "children": [{"object": "block", "type": "paragraph",
                      "paragraph": {"rich_text": txt(intro)}}],
    })
    print(f"Pagina creata: {title}")
    return page["id"], True


def ensure_embed(page_id, url):
    if not url:
        return
    for b in children(page_id):
        if b["type"] == "embed":
            if b["embed"].get("url") != url:
                notion("PATCH", f"blocks/{b['id']}", {"embed": {"url": url}})
            return
    notion("PATCH", f"blocks/{page_id}/children",
           {"children": [{"object": "block", "type": "embed", "embed": {"url": url}}]})


def ensure_db(page_id, title, props):
    for b in children(page_id):
        if b["type"] == "child_database" and b["child_database"]["title"] == title:
            existing = notion("GET", f"databases/{b['id']}")["properties"]
            missing = {k: v for k, v in props.items() if k not in existing}
            if missing:  # coloane noi adaugate in versiuni ulterioare ale scriptului
                notion("PATCH", f"databases/{b['id']}", {"properties": missing})
                print(f"Coloane adaugate in {title}: {', '.join(missing)}")
            return b["id"]
    db = notion("POST", "databases", {
        "parent": {"type": "page_id", "page_id": page_id},
        "is_inline": True,
        "title": txt(title),
        "properties": props,
    })
    print(f"Baza de date creata: {title}")
    return db["id"]


NEWS_PROPS = {
    "Titlu": {"title": {}},
    "Categorie": {"select": {}},
    "Sursă": {"rich_text": {}},
    "Link": {"url": {}},
    "Publicat": {"date": {}},
    "Rezumat": {"checkbox": {}},
}

# ---------------------------------------------------------------- Stiri


def fetch_feed(url):
    r = None
    for attempt in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=20)
            if r.status_code == 429 and attempt < 2:  # Google limiteaza uneori; reincercam
                time.sleep(10 * (attempt + 1))
                continue
            r.raise_for_status()
            break
        except Exception as e:  # o sursa picata nu opreste restul
            if attempt == 2 or r is None or r.status_code != 429:
                print(f"  ! nu am putut citi {url}: {e}")
                return []
    time.sleep(1)  # pauza intre fluxuri
    feed = feedparser.parse(r.content)
    items = []
    for e in feed.entries[:MAX_PER_FEED * 2]:
        link = e.get("link")
        title = (e.get("title") or "").strip()
        if not link or not title:
            continue
        source = (e.get("source") or {}).get("title") or feed.feed.get("title", "")
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        when = None
        for key in ("published", "updated"):
            if e.get(key):
                try:
                    when = parsedate_to_datetime(e[key]).astimezone(dt.timezone.utc)
                except Exception:
                    pass
                break
        items.append({"title": title, "link": link, "source": source,
                      "when": when or dt.datetime.now(dt.timezone.utc)})
    return items


def sync_news(db_id, feeds):
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=NEWS_KEEP_DAYS)
    existing = query_all(db_id)
    seen_links = {p["properties"]["Link"]["url"] for p in existing}
    seen_titles = {"".join(t["plain_text"] for t in p["properties"]["Titlu"]["title"]).lower()
                   for p in existing}

    added = 0
    for category, urls in feeds.items():
        new = 0
        for url in urls:
            for it in fetch_feed(url):
                if new >= MAX_PER_FEED:
                    break
                if it["when"] < cutoff or it["link"] in seen_links or it["title"].lower() in seen_titles:
                    continue
                notion("POST", "pages", {
                    "parent": {"database_id": db_id},
                    "properties": {
                        "Titlu": {"title": txt(it["title"])},
                        "Categorie": {"select": {"name": category}},
                        "Sursă": {"rich_text": txt(it["source"])},
                        "Link": {"url": it["link"]},
                        "Publicat": {"date": {"start": it["when"].isoformat()}},
                    },
                    "children": [{"object": "block", "type": "paragraph",
                                  "paragraph": {"rich_text": txt(PENDING)}}],
                })
                seen_links.add(it["link"])
                seen_titles.add(it["title"].lower())
                new += 1
        added += new

    removed = 0
    for p in existing:
        d = p["properties"]["Publicat"]["date"]
        if d and dt.datetime.fromisoformat(d["start"].replace("Z", "+00:00")) < cutoff:
            notion("PATCH", f"pages/{p['id']}", {"archived": True})
            removed += 1
    print(f"  stiri noi: {added}, arhivate: {removed}")

# ---------------------------------------------------------------- Rezumate AI


class GeminiLimit(Exception):
    pass


def article_text(url):
    """Textul articolului; linkurile Google News sunt decodate spre sursa reala."""
    import trafilatura
    if "news.google.com" in url:
        from googlenewsdecoder import gnewsdecoder
        try:
            res = gnewsdecoder(url, interval=1)
        except Exception:
            res = {}
        if not (res.get("success") or res.get("status")) or not res.get("decoded_url"):
            return None, url
        url = res["decoded_url"]
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}, timeout=20)
        if r.status_code >= 400:
            return None, url
        text = trafilatura.extract(r.text) or ""
    except Exception:
        return None, url
    return (text if len(text) > 400 else None), url


def gemini_bullets(title, text):
    prompt = (
        "Rezumă știrea de mai jos în 3-4 idei esențiale, în limba română. "
        "Fiecare idee pe un rând separat care începe cu \"- \", maximum 25 de cuvinte pe idee, "
        "fără introducere și fără concluzie. Păstrează cifrele importante.\n\n"
        f"Titlu: {title}\n\nText:\n{text[:8000]}"
    )
    global GEMINI_MODEL
    for attempt in range(5):
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
            headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
            json={"contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {"temperature": 0.2, "maxOutputTokens": 400}},
            timeout=60)
        if r.status_code == 404 and GEMINI_MODEL != "gemini-2.5-flash-lite":
            GEMINI_MODEL = "gemini-2.5-flash-lite"
            continue
        if r.status_code == 429:
            raise GeminiLimit(r.text[:200])
        if r.status_code >= 500:  # Gemini supraincarcat: asteptam si reincercam
            if attempt == 4:
                raise GeminiLimit(f"Gemini indisponibil ({r.status_code})")
            time.sleep(15 * (attempt + 1))
            continue
        r.raise_for_status()
        break
    parts = r.json()["candidates"][0]["content"]["parts"]
    out = "".join(p.get("text", "") for p in parts)
    lines = [re.sub(r"^\s*[-*•\d.)]+\s*", "", l).strip() for l in out.splitlines()]
    return [l.replace("**", "") for l in lines if len(l) > 3][:5]


def summarize(db_ids):
    if not GEMINI_KEY:
        print("  fara GEMINI_API_KEY; sar peste rezumate")
        return
    budget = SUMMARY_BUDGET
    ok = failed = 0
    for i, db_id in enumerate(db_ids):
        share = max(1, budget // (len(db_ids) - i))
        todo = notion("POST", f"databases/{db_id}/query", {
            "filter": {"property": "Rezumat", "checkbox": {"equals": False}},
            "sorts": [{"property": "Publicat", "direction": "descending"}],
            "page_size": share,
        })["results"]
        for p in todo:
            pr = p["properties"]
            title = "".join(t["plain_text"] for t in pr["Titlu"]["title"])
            text, real_url = article_text(pr["Link"]["url"] or "")
            blocks = [{"object": "block", "type": "heading_3",
                       "heading_3": {"rich_text": txt("Idei esențiale")}}]
            if text:
                try:
                    bullets = gemini_bullets(title, text)
                except GeminiLimit as e:
                    print(f"  limita Gemini atinsa, continui la urmatoarea rulare ({e})")
                    return
                time.sleep(5)  # planul gratuit permite cateva cereri pe minut
                ok += 1
                blocks += [{"object": "block", "type": "bulleted_list_item",
                            "bulleted_list_item": {"rich_text": txt(b)}} for b in bullets]
            else:
                failed += 1
                blocks.append({"object": "block", "type": "paragraph", "paragraph": {
                    "rich_text": txt(FAIL_TEXT + " (site cu abonament sau blocat).")}})
            blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [
                {"type": "text", "text": {"content": "Citește articolul complet →", "link": {"url": real_url}}}]}})
            for b in children(p["id"]):  # scoatem mesajul "apare in cel mult o ora"
                if b["type"] == "paragraph" and PENDING in "".join(
                        t["plain_text"] for t in b["paragraph"]["rich_text"]):
                    notion("DELETE", f"blocks/{b['id']}")
            notion("PATCH", f"blocks/{p['id']}/children", {"children": blocks})
            notion("PATCH", f"pages/{p['id']}", {"properties": {"Rezumat": {"checkbox": True}}})
            budget -= 1
        print(f"  rezumate AI: {ok}, articole care nu s-au putut citi: {failed}")

def redo_failed(db_ids):
    """Reia stirile Google News marcate gresit ca necitibile (linkul nu fusese decodat)."""
    redone = 0
    for db_id in db_ids:
        pages = query_all(db_id, {"filter": {"and": [
            {"property": "Rezumat", "checkbox": {"equals": True}},
            {"property": "Link", "url": {"contains": "news.google.com"}}]}})
        for p in pages:
            blocks = children(p["id"])
            texts = " ".join(
                "".join((t.get("href") or "") + t["plain_text"] for t in b[b["type"]].get("rich_text", []))
                for b in blocks if b["type"] in ("paragraph", "heading_3", "bulleted_list_item"))
            if FAIL_TEXT in texts and "Citește articolul" in texts and "news.google.com" in texts:
                for b in blocks:
                    notion("DELETE", f"blocks/{b['id']}")
                notion("PATCH", f"pages/{p['id']}", {"properties": {"Rezumat": {"checkbox": False}}})
                redone += 1
    print(f"  stiri repuse la coada pentru rezumat: {redone}")

# ---------------------------------------------------------------- Rezerve aur


def sync_reserves(db_id):
    existing = query_all(db_id)
    hour = dt.datetime.now(dt.timezone.utc).hour
    if existing and hour != 6 and os.environ.get("FORCE_RESERVES") != "1":
        print("  rezervele se actualizeaza o data pe zi (06:00 UTC); sar peste")
        return
    r = requests.get("https://xaus.com/api/v1/reserves", headers=UA, timeout=30)
    r.raise_for_status()
    data = r.json()
    rows = [x for x in data.get("reserves", []) if not x.get("isInstitution") and x.get("rank")]
    rows.sort(key=lambda x: x["rank"])
    rows = rows[:RESERVES_TOP]
    for p in existing:
        notion("PATCH", f"pages/{p['id']}", {"archived": True})
    for x in rows:
        t = float(x.get("t") or 0)
        prev = float(x.get("prev") if x.get("prev") is not None else t)
        notion("POST", "pages", {
            "parent": {"database_id": db_id},
            "properties": {
                "Țară": {"title": txt(x.get("country", ""))},
                "Rang": {"number": x["rank"]},
                "Tone": {"number": round(t, 2)},
                "Schimbare (tone)": {"number": round(t - prev, 2)},
                "Perioadă": {"rich_text": txt(x.get("ref", ""))},
                "Instituție": {"rich_text": txt(x.get("institution", ""))},
            },
        })
    print(f"  rezerve: {len(rows)} tari (sursa actualizata {data.get('updated')})")

# ---------------------------------------------------------------- Trenduri


def sync_trending(table_id, history_id):
    headers = dict(UA)
    if CG_KEY:
        headers["x-cg-demo-api-key"] = CG_KEY
    r = requests.get("https://api.coingecko.com/api/v3/search/trending", headers=headers, timeout=30)
    r.raise_for_status()
    coins = [c["item"] for c in r.json().get("coins", [])]
    today = dt.date.today().isoformat()

    # 1. Istoric: o intrare pe moneda pe zi (prima rulare din zi)
    logged_today = query_all(history_id, {"filter": {"property": "Data", "date": {"equals": today}}})
    if not logged_today:
        for i, c in enumerate(coins, 1):
            notion("POST", "pages", {
                "parent": {"database_id": history_id},
                "properties": {
                    "Monedă": {"title": txt(c["name"])},
                    "Simbol": {"rich_text": txt(c["symbol"])},
                    "ID": {"rich_text": txt(c["id"])},
                    "Data": {"date": {"start": today}},
                    "Rang": {"number": i},
                },
            })

    # 2. Numaram aparitiile pe 7 si 30 de zile
    since30 = (dt.date.today() - dt.timedelta(days=29)).isoformat()
    since7 = (dt.date.today() - dt.timedelta(days=6)).isoformat()
    hist = query_all(history_id, {"filter": {"property": "Data", "date": {"on_or_after": since30}}})
    stats = {}
    for p in hist:
        pr = p["properties"]
        cid = "".join(t["plain_text"] for t in pr["ID"]["rich_text"])
        s = stats.setdefault(cid, {
            "name": "".join(t["plain_text"] for t in pr["Monedă"]["title"]),
            "symbol": "".join(t["plain_text"] for t in pr["Simbol"]["rich_text"]),
            "d7": set(), "d30": set(), "today": None, "mcap": None})
        day = pr["Data"]["date"]["start"][:10]
        s["d30"].add(day)
        if day >= since7:
            s["d7"].add(day)
    for i, c in enumerate(coins, 1):
        s = stats.setdefault(c["id"], {"name": c["name"], "symbol": c["symbol"],
                                       "d7": {today}, "d30": {today}, "mcap": None})
        s["today"] = i
        s["mcap"] = c.get("market_cap_rank")

    ranked = sorted(stats.items(), key=lambda kv: (kv[1]["today"] is None, kv[1]["today"] or 0,
                                                   -len(kv[1]["d7"]), -len(kv[1]["d30"])))[:TREND_TOP]

    # 3. Rescriem tabelul vizibil
    for p in query_all(table_id):
        notion("PATCH", f"pages/{p['id']}", {"archived": True})
    for cid, s in ranked:
        props = {
            "Monedă": {"title": txt(s["name"])},
            "Simbol": {"rich_text": txt(s["symbol"].upper())},
            "Zile în top (7z)": {"number": len(s["d7"])},
            "Zile în top (30z)": {"number": len(s["d30"])},
            "CoinGecko": {"url": f"https://www.coingecko.com/en/coins/{cid}"},
        }
        if s["today"] is not None:
            props["Loc azi"] = {"number": s["today"]}
        if s.get("mcap"):
            props["Loc market cap"] = {"number": s["mcap"]}
        notion("POST", "pages", {"parent": {"database_id": table_id}, "properties": props})
    print(f"  trenduri: {len(coins)} azi, {len(ranked)} in tabel")

# ---------------------------------------------------------------- Main


def main():
    if not TOKEN or len(PARENT) != 32:
        sys.exit("Lipsesc NOTION_TOKEN sau NOTION_PARENT_PAGE (ID de 32 de caractere).")

    errors = []

    def step(name, fn, *args):
        print(name)
        try:
            fn(*args)
        except Exception as e:
            traceback.print_exc()
            print(f"  ! eroare: {e}")
            errors.append(name)

    econ, _ = ensure_page(PARENT, "Știri economice", "📰",
                          "Titluri economice pe categorii, actualizate în fiecare oră. Filtrează după Categorie.")
    btc, _ = ensure_page(PARENT, "Bitcoin și crypto", "🪙",
                         "Prețuri live (widget) și știri despre Bitcoin și crypto majore.")
    gold, _ = ensure_page(PARENT, "Aur", "🥇",
                          "Preț live (widget), știri despre aur și țările cu cele mai mari rezerve.")
    trend, _ = ensure_page(PARENT, "Trenduri crypto", "🔥",
                           "Cele mai căutate monede pe CoinGecko: azi, ultimele 7 și 30 de zile.")

    if WIDGET_URL:
        ensure_embed(btc, f"{WIDGET_URL}/btc.html")
        ensure_embed(gold, f"{WIDGET_URL}/aur.html")

    econ_db = ensure_db(econ, "Știri economice", NEWS_PROPS)
    btc_db = ensure_db(btc, "Știri crypto", NEWS_PROPS)
    gold_db = ensure_db(gold, "Știri aur", NEWS_PROPS)
    res_db = ensure_db(gold, "Rezerve de aur pe țări", {
        "Țară": {"title": {}}, "Rang": {"number": {}}, "Tone": {"number": {"format": "number_with_commas"}},
        "Schimbare (tone)": {"number": {}}, "Perioadă": {"rich_text": {}}, "Instituție": {"rich_text": {}},
    })
    trend_db = ensure_db(trend, "Trenduri crypto", {
        "Monedă": {"title": {}}, "Simbol": {"rich_text": {}}, "Loc azi": {"number": {}},
        "Zile în top (7z)": {"number": {}}, "Zile în top (30z)": {"number": {}},
        "Loc market cap": {"number": {}}, "CoinGecko": {"url": {}},
    })
    hist_db = ensure_db(trend, "Istoric trenduri (nu edita)", {
        "Monedă": {"title": {}}, "Simbol": {"rich_text": {}}, "ID": {"rich_text": {}},
        "Data": {"date": {}}, "Rang": {"number": {}},
    })

    step("Stiri economice", sync_news, econ_db, ECON_FEEDS)
    step("Stiri crypto", sync_news, btc_db, CRYPTO_FEEDS)
    step("Stiri aur", sync_news, gold_db, GOLD_FEEDS)
    if os.environ.get("REDO_FAILED") == "1":
        step("Reluare rezumate esuate", redo_failed, [econ_db, btc_db, gold_db])
    step("Rezumate AI", summarize, [econ_db, btc_db, gold_db])
    step("Rezerve aur", sync_reserves, res_db)
    step("Trenduri crypto", sync_trending, trend_db, hist_db)

    if errors:
        sys.exit(f"Pasi cu erori: {', '.join(errors)}")
    print("Gata.")


if __name__ == "__main__":
    main()
