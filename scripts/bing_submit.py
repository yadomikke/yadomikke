"""大事なページ・新しいページのURLを、Bing の「URLの送信」API で毎日送る(手作業の URL 送信の代わり)。

 - APIキーは GitHub Secrets の BING_API_KEY だけに置く(画面やログには出さない)
 - 送る順番: まだ送っていないページ(浅いページ → エリア×条件 → 宿のページ) → 7日以上送っていない大事なページ
 - 1日に送れる数(クォータ)は Bing に聞いて、その数まで送る
 - 送った記録は data/bing_submit.json。失敗してもサイトの更新には影響しません
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JST = timezone(timedelta(hours=9))
API = "https://ssl.bing.com/webmaster/api.svc/json/"
RESEND_DAYS = 7     # 大事なページ(トップ・日程別・エリアのページ)は、7日ごとに送り直す
MAX_BATCH = 500     # 1回の送信の上限(Bing の仕様)
DATE_HUBS = {"", "about", "guide", "konya", "ashita", "imakara", "shumatsu", "renkyu", "nenmatsu", "xmas", "kinenbi"}
SCENE_ORDER = ["nenmatsu", "renkyu", "renkyu2", "shumatsu", "konya", "ashita", "xmas"]
LOW = {"privacy", "stats", "report", "souba", "ugoki"}


def depth(url, base):
    rel = url[len(base):].strip("/")
    return len([x for x in rel.split("/") if x]) if rel else 0


def is_hotel(url, base):
    return url[len(base):].startswith("/hotel/")


def rank(url, base):
    """先に送るほど小さい: トップ・日程別 → エリア・条件ごとの日付ページ → エリアや条件のまとめ → エリア×条件 → 説明のページ → 宿のページ"""
    rel = url[len(base):].strip("/")
    head = rel.split("/")[0] if rel else ""
    if is_hotel(url, base):
        return (4, depth(url, base))
    if head in LOW:
        return (3, depth(url, base))
    if head in DATE_HUBS and depth(url, base) <= 1:
        return (0, 0)
    # エリア・条件ごとの日付ページ(年末年始・連休・今週末)は、検索が多い時期なので先に送る(年末年始を最優先)
    tail = rel.split("/")[-1] if rel else ""
    if depth(url, base) == 2 and tail in SCENE_ORDER:
        return (0, 1 + SCENE_ORDER.index(tail))
    return (1 if "-" not in head else 2, depth(url, base))


def pick_urls(urls, sent, today, base, limit):
    """送るURLを選ぶ。sent は {URL: 最後に送った日(YYYY-MM-DD)}"""
    if limit <= 0:
        return []
    new = [u for u in urls if u not in sent]
    # 新しいページ: トップ・日程別 → エリア → エリア×条件 → 説明のページ → 宿のページ
    new.sort(key=lambda u: rank(u, base))
    old = []
    for u in urls:
        if u in sent and depth(u, base) <= 1 and not is_hotel(u, base):
            try:
                age = (date.fromisoformat(today) - date.fromisoformat(sent[u])).days
            except ValueError:
                age = RESEND_DAYS
            if age >= RESEND_DAYS:
                old.append(u)
    return (new + old)[:limit]


def call(method, key, body=None, query=None):
    q = dict(query or {}, apikey=key)
    url = API + method + "?" + urllib.parse.urlencode(q)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("Message", "")
        except Exception:
            msg = ""
        # APIキーがメッセージに混ざらないように消してから伝える
        raise RuntimeError(f"HTTP {e.code} {msg}".replace(key, "<KEY>")) from None
    except Exception as e:
        raise RuntimeError(str(e).replace(key, "<KEY>")) from None


def main():
    key = os.environ.get("BING_API_KEY", "").strip()
    if not key:
        print("Bing: BING_API_KEY が設定されていないため、送りません")
        return 0
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    base = cfg["site"]["url"].rstrip("/")
    sm = ROOT / "public" / "sitemap.xml"
    if not sm.exists():
        print("Bing: sitemap.xml がないため、送りません")
        return 0
    urls = re.findall(r"<loc>([^<]+)</loc>", sm.read_text(encoding="utf-8"))
    rec_path = ROOT / "data" / "bing_submit.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.exists() else {"sent": {}}
    today = datetime.now(JST).date().isoformat()
    try:
        q = call("GetUrlSubmissionQuota", key, query={"siteUrl": base}).get("d") or {}
        limit = min(int(q.get("DailyQuota", 0)), MAX_BATCH)
        print(f"Bing: 今日送れる数 {q.get('DailyQuota')} 件(今月の残り {q.get('MonthlyQuota')} 件)")
    except Exception as e:
        print(f"Bing: 送れる数を確認できませんでした({e})。今回は送りません")
        return 0
    todo = pick_urls(urls, rec["sent"], today, base, limit)
    if not todo:
        print("Bing: 送るURLはありません")
        return 0
    try:
        call("SubmitUrlbatch", key, body={"siteUrl": base, "urlList": todo})
    except Exception as e:
        print(f"Bing: 送れませんでした({e})。次回やり直します")
        return 0
    for u in todo:
        rec["sent"][u] = today
    keep = set(urls)
    rec["sent"] = {u: d for u, d in rec["sent"].items() if u in keep}
    rec_path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    n_hotel = sum(1 for u in todo if is_hotel(u, base))
    print(f"Bing: {len(todo)} 件を送りました(宿のページ {n_hotel} 件)。例: {', '.join(todo[:5])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
