"""大事なページ・新しいページのURLを、Bing の「URLの送信」API で毎日送る(手作業の URL 送信の代わり)。

 - APIキーは GitHub Secrets の BING_API_KEY だけに置く(画面やログには出さない)
 - 送る順番: まだ送っていないページ(浅いページ → エリア×条件 → 宿のページ) → 7日以上送っていない大事なページ
 - 泊まる日が3〜21日先に近づいた人気の温泉地の日付ページは、7日ごとに送り直す(1日25件まで。新しい空室を読み直してもらうため)
 - 1日に送れる数(クォータ)は Bing に聞いて、その数まで送る
 - 送った記録は data/bing_submit.json。失敗してもサイトの更新には影響しません
 - あわせて、Bing の登録ページ数・巡回数・エラー・表示回数を毎日 data/bing_stats.json に記録する(進み具合の確認用)
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from scenes import is_rest_eve

ROOT = Path(__file__).resolve().parent.parent
JST = timezone(timedelta(hours=9))
API = "https://ssl.bing.com/webmaster/api.svc/json/"
RESEND_DAYS = 7     # 大事なページ(トップ・日程別・エリアのページ)は、7日ごとに送り直す
MAX_BATCH = 500     # 1回の送信の上限(Bing の仕様)
DATE_HUBS = {"", "about", "guide", "column", "konya", "ashita", "imakara", "shumatsu", "renkyu", "nenmatsu", "xmas", "kinenbi", "raishumatsu", "christmas", "renkyu2"}
# 日程のページを送る順番(近い行事から)。土曜日・祝日の前日などの日付ページと、2週間以内の平日の日付ページは、これより先に送る
SCENE_ORDER = ["christmas", "nenmatsu", "raishumatsu", "shumatsu", "renkyu", "renkyu2", "konya", "ashita", "xmas"]
NEAR_DAYS = 14      # 平日の日付ページは、何日先までを日程別のページより先に送るか(土曜日・祝日の前日などは、先の日付でも最優先)
NEAR_MIN = 3        # これより近い日付のページは送らない(Bing に登録されるまでに日付が過ぎてしまうため)
# 見出しを変えた日。これより前に送った日程のページは、新しい見出しを読み直してもらうため、1回だけ送り直す
TITLE_CHANGED = "2026-12-09"
# 泊まる人が特に多い日(土曜日・祝日の前日のほかに)。日付ページは、こうした日を先に送る
BUSY_MD = {"12-24", "12-31", "01-01"}
RESEND_SHARE = 20   # 1日の送信枠のうち、送り直しに使う数(残りは、まだ送っていないページ)
LOW = {"privacy", "report"}
# ヤドミッケ独自の観測データのページ(空室指数・統計・料金相場・空きが出た宿・コラム)。トップと同じく最優先で送る
# (12/14の確認で、傾向を聞く質問ではこれらのページがほぼ独占的に使われた)
DATA_PAGES = {"shisu", "stats", "souba", "ugoki", "column"}
KEEP_SHARE = 5      # 1日の送信枠のうち、トップ・全国の日程ページの7日ごとの送り直しに必ず使う数(新しいページが多くても後回しにしない)
# 12/24のChatGPTテストを受けた見直し: 送信枠(1日100件)に対して未送信の日付ページが約2,800件あるため、
# 「人気の温泉地」の日付ページを、先の日付でも、ほかの温泉地の近い日付より先に送る。
# 条件×日付のページは、よく聞かれる条件(露天・記念日・子連れ・ペット)だけを日付ページと同じ扱いにする
POP_TOP = 25        # config.json の並びで、この順位より前の温泉地を「人気の温泉地」とする
MAIN_FEATS = {"roten", "kinenbi", "kids", "pet"}
AREA_SCENES = {"renkyu", "renkyu2", "nenmatsu", "shumatsu"}   # 温泉地の連休・年末年始のまとめページ(3日分をまとめて聞く質問向け)。日付ページより先に送る
# 12/26のChatGPTテストを受けた見直し: ページは新しいのに、ChatGPT(Bing)が古いコピー(半月前の空室)を読んでいた。
# 泊まる日が近づいた人気の温泉地の日付ページは、前回の送信から7日たったら送り直し、新しい空室を読み直してもらう
NEAR_RESEND_AHEAD = 21   # 泊まる日がこの日数以内(かつ NEAR_MIN 日より先)の日付ページが対象
NEAR_RESEND_SHARE = 25   # 1日の送信枠のうち、この送り直しに使う数の上限
CHECK_PER_DAY = 30  # 送ったURLのうち、Bing が巡回したかを毎日調べる数
CHECK_AGAIN = 3     # まだ巡回されていなかったURLを、何日ごとに調べ直すか
INFO_GAP = 2.0      # 巡回の確認(GetUrlInfo)を続けて問い合わせるときの間隔(秒)。速すぎると Bing に断られる(ThrottleHost)
INFO_WAIT = 30      # 断られたときに待つ秒数(1回だけやり直す)
WATCH_PER_DAY = 15  # 見張るURL(data/bing_watch.json: ChatGPTのテストで引用されなかったページなど)を、毎日調べる数(巡回の確認の枠から)
WATCH_SEND = 15     # 見張るURLのうち、Bing がまだ巡回していないものを、毎日優先して送る数
WATCH_RESEND = 3    # 見張るURLを送り直す間隔(日)


def depth(url, base):
    rel = url[len(base):].strip("/")
    return len([x for x in rel.split("/") if x]) if rel else 0


def is_hotel(url, base):
    return url[len(base):].startswith("/hotel/")


def page_date(url, base):
    """日付ページ(全国 /2026-12-19/ ・エリア /箱根/2026-12-19/)の日付(それ以外は None)"""
    tail = url[len(base):].strip("/").split("/")[-1]
    return tail if depth(url, base) in (1, 2) and re.match(r"^\d{4}-\d{2}-\d{2}$", tail) else None


def busy(pd, holidays):
    """泊まる人が多い日(次の日が休みの夜・クリスマスイブ・大晦日・元日)なら 0、そうでなければ 1"""
    d = date.fromisoformat(pd)
    return 0 if is_rest_eve(d, holidays) or pd[5:] in BUSY_MD else 1


def area_pop(url, base, order):
    """温泉地の人気の順(config.json の並び。箱根・熱海…が先)。温泉地のページでなければ 0"""
    if not order:
        return 0
    head = url[len(base):].strip("/").split("/")[0]
    if head.split("-")[0] not in order and not head.split("-")[0].isalpha():
        return 0   # 全国のページ(/2026-12-19/ など)
    return order.get(head.split("-")[0], len(order))


def rank(url, base, today=None, holidays=(), order=None):
    """先に送るほど小さい: トップ・日程別 → 土曜日・祝日の前日などの日付ページ(クリスマス・来週末を含む。先の日付も。近い日から)
    → 2週間以内の平日の日付ページ → エリア・条件ごとの日付ページ → エリアや条件のまとめ → エリア×条件 → 説明のページ → 宿のページ"""
    rel = url[len(base):].strip("/")
    head = rel.split("/")[0] if rel else ""
    pop = area_pop(url, base, order)   # 同じ順番なら、人気の温泉地(検索が多い)を先に
    if is_hotel(url, base):
        return (4, depth(url, base))
    if head in LOW:
        return (3, depth(url, base))
    if head in DATE_HUBS and depth(url, base) <= 1:
        return (0, 0)
    if head in DATA_PAGES and depth(url, base) <= 2:
        return (0, 0)
    tail = rel.split("/")[-1] if rel else ""
    tier = 0 if pop < POP_TOP else 1
    # 温泉地の連休・年末年始のまとめページ(/軽井沢/renkyu2/)は、日付ページより先に(人気の温泉地から)
    if depth(url, base) == 2 and "-" not in head and tail in AREA_SCENES:
        return (0, 0.45, tier, SCENE_ORDER.index(tail), pop)
    # 条件×日付のページは、よく聞かれる条件だけを日付ページの扱いに(ほかの条件は後回し)
    if depth(url, base) == 2 and "-" in head and page_date(url, base) and head.split("-", 1)[1] not in MAIN_FEATS:
        return (2, depth(url, base), page_date(url, base), pop)
    # 2週間以内の日付ページは、日程別のページより先に送る(泊まる人が多い日 → 近い日付の順)
    pd = page_date(url, base)
    if pd and today:
        # 泊まる人が多い日(土曜日・祝日の前日など)の日付ページは、先の日付でも最優先(近い日から)。平日は2週間先までをその次に
        ahead, bz = (date.fromisoformat(pd) - date.fromisoformat(today)).days, busy(pd, holidays)
        if depth(url, base) == 2 and "-" in head and bz == 0:
            # 温泉地×条件の日付ページ(/箱根-露天/2026-12-24/): 2週間以内は、同じ日の温泉地の日付ページのすぐあと(アイタヨが強い質問のため)。
            # それより先は、温泉地の日付ページ(近い平日を含む)のあと
            return (0, 0.5, tier, 0, pd, 2, 1, pop) if ahead <= NEAR_DAYS else (0, 0.5, tier, 2, pd, 9, 9, pop)
        if depth(url, base) == 1 and bz == 0:
            return (0, 0.4, pd)   # 全国の日付ページ(泊まる人が多い日)は数が少なく大事なので、温泉地ごとのページより先に
        if bz == 0 or ahead <= NEAR_DAYS:
            return (0, 0.5, tier, bz, pd, depth(url, base), 0, pop)   # 人気の温泉地 → 同じ日なら全国のページを先に
    # クリスマス・来週末のページは、その日付の日付ページと同じ順番で送る(クリスマスは12/23の日付ページの前)
    if depth(url, base) == 2 and today and tail in ("christmas", "raishumatsu"):
        t = date.fromisoformat(today)
        key = (f"{t.year}-12-22" if tail == "christmas" else (t + timedelta(days=(5 - t.weekday()) % 7 + 7)).isoformat())
        return (0, 0.5, tier, 0, key, 3, int("-" in head), pop)   # 温泉地のページ → 温泉地×条件のページ
    # エリア・条件ごとの日付ページ(年末年始・連休・今週末)は、検索が多い時期なので先に送る
    if depth(url, base) == 2 and tail in SCENE_ORDER:
        return (0, 1 + SCENE_ORDER.index(tail), pop)
    # エリアの日付ごとのページ(/草津/2026-12-30/)は、日程別のページの次に送る(近い日付から)
    if depth(url, base) == 2 and re.match(r"^\d{4}-\d{2}-\d{2}$", tail):
        return (0, 1 + len(SCENE_ORDER), busy(tail, holidays), tail, pop)
    return (1 if "-" not in head else 2, depth(url, base), pop)


def is_core(url, base):
    """トップ・全国の日程ページ・全国の日付ページ・独自データのページ(いちばん大事なページ)"""
    rel = url[len(base):].strip("/")
    head = rel.split("/")[0] if rel else ""
    return (depth(url, base) <= 1 and (head in DATE_HUBS or page_date(url, base) is not None)) or (head in DATA_PAGES and depth(url, base) <= 2)


def load_watch(base):
    """見張るURL(data/bing_watch.json の urls。「/kusatsu/2027-01-09/」の形)"""
    try:
        w = json.loads((ROOT / "data" / "bing_watch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [base + "/" + str(u).strip("/") + "/" for u in w.get("urls", []) if str(u).strip("/")]


def watch_alive(u, base, today):
    """日付ページなら、泊まる日が過ぎていないこと"""
    pd = page_date(u, base)
    return not pd or pd >= today


def pick_watch_checks(watch, rec, today, base, n=WATCH_PER_DAY):
    """見張るURLのうち、まだ巡回が確認できていないもの(CHECK_AGAIN 日以内に調べたものは除く)"""
    w = rec.get("watch", {})
    t = date.fromisoformat(today)
    out = []
    for u in watch:
        c = w.get(u, {})
        if not watch_alive(u, base, today) or (c.get("crawled") and c["crawled"] >= (rec.get("sent", {}).get(u) or "")):
            continue
        if c.get("checked") and (t - date.fromisoformat(c["checked"])).days < CHECK_AGAIN:
            continue
        out.append(u)
    return out[:n]


def watch_sends(watch, rec, today, base, urls):
    """見張るURLのうち、Bing がまだ巡回していない(または送った後に巡回していない)ものを優先して送る(WATCH_RESEND 日ごと)"""
    w, sent = rec.get("watch", {}), rec.get("sent", {})
    have = set(urls)
    t = date.fromisoformat(today)
    out = []
    for u in watch:
        if u not in have or not watch_alive(u, base, today):
            continue
        c = w.get(u, {})
        if c.get("crawled") and c["crawled"] >= (sent.get(u) or ""):
            continue
        if sent.get(u) and (t - date.fromisoformat(sent[u])).days < WATCH_RESEND:
            continue
        out.append(u)
    return out[:WATCH_SEND]


def watch_line(watch, rec, base, today):
    w = rec.get("watch", {})
    live = [u for u in watch if watch_alive(u, base, today)]
    if not live:
        return ""
    chk = [u for u in live if u in w]
    cr = [u for u in chk if w[u].get("crawled")]
    no = [u[len(base):] for u in chk if not w[u].get("crawled")]
    return (f"Bing: 見張るURL {len(live)}件のうち、調べた{len(chk)}件・巡回済み{len(cr)}件"
            + (f"(まだ巡回されていない: {', '.join(no[:8])}" + (" など" if len(no) > 8 else "") + ")" if no else ""))


def pick_urls(urls, sent, today, base, limit, holidays=(), order=None, first=()):
    """送るURLを選ぶ。sent は {URL: 最後に送った日(YYYY-MM-DD)}。first は最優先で送るURL(見張るURLなど)"""
    if limit <= 0:
        return []
    rk = lambda u: rank(u, base, today, holidays, order)  # noqa: E731
    # 日付が過ぎた日付ページは送らない
    urls = [u for u in urls if not (page_date(u, base) and (date.fromisoformat(page_date(u, base)) - date.fromisoformat(today)).days < NEAR_MIN)]
    new = [u for u in urls if u not in sent]
    # 新しいページ: トップ・近い日付 → 日程別 → エリア → エリア×条件 → 説明のページ → 宿のページ
    new.sort(key=rk)
    # 見出しを変える前に送った日程のページ(/箱根/今週末/、/箱根-露天/年末年始/ など)は、1日 RESEND_SHARE 件まで送り直す
    tail = lambda u: u[len(base):].strip("/").split("/")[-1]  # noqa: E731
    redo = sorted([u for u in urls if u in sent and sent[u] < TITLE_CHANGED and depth(u, base) == 2 and tail(u) in SCENE_ORDER],
                  key=rk)[:min(RESEND_SHARE, limit // 5)]
    old = []
    for u in urls:
        if u in sent and (depth(u, base) <= 1 or is_core(u, base)) and not is_hotel(u, base):
            try:
                age = (date.fromisoformat(today) - date.fromisoformat(sent[u])).days
            except ValueError:
                age = RESEND_DAYS
            if age >= RESEND_DAYS:
                old.append(u)
    # トップ・全国の日程ページの送り直しは、毎日 KEEP_SHARE 件まで新しいページより先に(大事な順・送ってから長い順)
    keep = sorted([u for u in old if is_core(u, base)], key=lambda u: (rk(u), sent[u]))[:KEEP_SHARE]
    near = near_resend(urls, sent, today, base, holidays, order)[:min(NEAR_RESEND_SHARE, limit // 4)]
    rest = [u for u in old if u not in keep and u not in near]
    first = [u for u in first if u in set(urls)]
    out, seen = [], set()
    for u in list(first) + redo + keep + near + new + rest:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out[:limit]


def near_resend(urls, sent, today, base, holidays=(), order=None):
    """泊まる日が近づいた(NEAR_MIN〜NEAR_RESEND_AHEAD 日先)人気の温泉地の日付ページ(温泉地 /箱根/2027-01-09/ と、
    よく聞かれる条件 /箱根-露天/2027-01-09/)のうち、前回の送信から RESEND_DAYS 日以上たったもの。
    泊まる人が多い日(土曜日・祝日の前日など) → 近い日付 → 人気の順"""
    out = []
    t = date.fromisoformat(today)
    for u in urls:
        pd = page_date(u, base)
        if not pd or u not in sent or depth(u, base) != 2:
            continue
        head = u[len(base):].strip("/").split("/")[0]
        if "-" in head and head.split("-", 1)[1] not in MAIN_FEATS:
            continue
        pop = area_pop(u, base, order)
        if order and pop >= POP_TOP:
            continue
        ahead = (date.fromisoformat(pd) - t).days
        try:
            age = (t - date.fromisoformat(sent[u])).days
        except ValueError:
            age = RESEND_DAYS
        if NEAR_MIN <= ahead <= NEAR_RESEND_AHEAD and age >= RESEND_DAYS:
            out.append(((busy(pd, holidays), pd, int("-" in head), pop), u))
    return [u for _, u in sorted(out)]


def url_kind(url, base):
    """調べた結果をまとめる分け方"""
    rel = url[len(base):].strip("/")
    if is_hotel(url, base):
        return "宿のページ"
    if page_date(url, base):
        return "全国の日付ページ" if depth(url, base) == 1 else "温泉地の日付ページ"
    if is_core(url, base):
        return "トップ・全国の日程ページ"
    if depth(url, base) == 2:
        return "温泉地の日程ページ"
    return "温泉地・条件のページ" if rel else "トップ・全国の日程ページ"


def pick_checks(rec, today, base, n=CHECK_PER_DAY):
    """巡回されたかを調べるURL: 送ってから2〜30日のもの。まだ巡回されていないものを、分け方ごとに順番に(送った日が古い順)"""
    chk = rec.get("check", {})
    t = date.fromisoformat(today)
    groups = {}
    for u, d in sorted(rec.get("sent", {}).items(), key=lambda x: x[1]):
        try:
            age = (t - date.fromisoformat(d)).days
        except ValueError:
            continue
        c = chk.get(u, {})
        if not 2 <= age <= 30 or c.get("crawled") and c.get("crawled") >= d:
            continue
        if c.get("checked") and (t - date.fromisoformat(c["checked"])).days < CHECK_AGAIN:
            continue
        groups.setdefault(url_kind(u, base), []).append(u)
    out = []
    while len(out) < n and any(groups.values()):
        for g in list(groups):
            if groups[g] and len(out) < n:
                out.append(groups[g].pop(0))
    return out


def check_line(rec, base):
    """分け方ごとに「調べた数・巡回済み・送ってから巡回までの日数(中央値)」の一文"""
    agg = {}
    for u, c in rec.get("check", {}).items():
        a = agg.setdefault(url_kind(u, base), [0, 0, []])
        a[0] += 1
        if c.get("crawled") and c.get("sent") and c["crawled"] >= c["sent"]:
            a[1] += 1
            a[2].append((date.fromisoformat(c["crawled"]) - date.fromisoformat(c["sent"])).days)
    if not agg:
        return "Bing: 巡回の確認はまだ記録がありません"
    parts = []
    for k, (n, ok, ds) in sorted(agg.items()):
        med = f"・送ってから約{sorted(ds)[len(ds) // 2]}日" if ds else ""
        parts.append(f"{k} {ok}/{n}件{med}")
    return "Bing: 送ったURLの巡回 " + "、".join(parts)


def url_info(key, base, u, sleep=time.sleep):
    """1つのURLの巡回の記録を Bing に聞く。間隔をあけ、「速すぎる」と断られたら少し待って1回だけやり直す"""
    sleep(INFO_GAP)
    try:
        return call("GetUrlInfo", key, query={"siteUrl": base, "url": u}).get("d") or {}
    except RuntimeError as e:
        if "Throttle" not in str(e):
            raise
        print(f"Bing: 問い合わせが速すぎると言われたので、{INFO_WAIT}秒待ってやり直します")
        sleep(INFO_WAIT)
        return call("GetUrlInfo", key, query={"siteUrl": base, "url": u}).get("d") or {}


def check_urls(key, base, rec, today, watch=()):
    """送ったURLを毎日 CHECK_PER_DAY 件、Bing が巡回したか調べて rec["check"] に残す(送信の枠は使わない)。
    見張るURL(watch)は、そのうち WATCH_PER_DAY 件まで先に調べて rec["watch"] に残す"""
    wl = rec.setdefault("watch", {})
    wq = pick_watch_checks(list(watch), rec, today, base)
    for u in wq:
        try:
            d = url_info(key, base, u)
        except Exception as e:
            print(f"Bing: 見張るURLの確認ができませんでした({e})")
            break
        wl[u] = {"sent": rec.get("sent", {}).get(u), "checked": today, "crawled": safe_date(d.get("LastCrawledDate")),
                 "found": safe_date(d.get("DiscoveryDate")), "status": d.get("HttpStatus")}
    rec["watch"] = {u: c for u, c in wl.items() if u in set(watch) and watch_alive(u, base, today)}
    line = watch_line(list(watch), rec, base, today)
    if line:
        print(line)
    chk = rec.setdefault("check", {})
    for u in pick_checks(rec, today, base, CHECK_PER_DAY - len(wq)):
        try:
            d = url_info(key, base, u)
        except Exception as e:
            print(f"Bing: 巡回の確認ができませんでした({e})")
            break
        cr, fd = safe_date(d.get("LastCrawledDate")), safe_date(d.get("DiscoveryDate"))
        chk[u] = {"sent": rec["sent"].get(u), "checked": today, "crawled": cr, "found": fd, "status": d.get("HttpStatus")}
    # 古い記録は捨てる(120日より前に調べたもの)
    lim = (date.fromisoformat(today) - timedelta(days=120)).isoformat()
    rec["check"] = {u: c for u, c in chk.items() if c.get("checked", "") >= lim}
    print(check_line(rec, base))


def safe_date(s):
    """Bing の日付を読む。まだ巡回していないとき(0001年など)や読めないときは None"""
    try:
        d = bing_date(s)
    except (OverflowError, OSError, ValueError):
        return None
    return d if d and d >= "2000" else None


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


def bing_date(s):
    """Bing の日付("/Date(1764633600000-0800)/" など)を YYYY-MM-DD(日本時間)にする。読めなければ None"""
    m = re.search(r"/Date\((-?\d+)", str(s or ""))
    if not m:
        return None
    return datetime.fromtimestamp(int(m.group(1)) / 1000, JST).date().isoformat()


CRAWL_KEYS = {"InIndex": "index", "CrawledPages": "crawled", "CrawlErrors": "errors", "InLinks": "inlinks",
              "Code4xx": "c4xx", "Code5xx": "c5xx", "BlockedByRobotsTxt": "robots_blocked"}


def merge_stats(stats, crawl, traffic, today):
    """Bing の巡回の集計(日ごと)と、検索での表示・クリック(日ごと)を、記録 stats["days"][日付] にまとめる"""
    days = stats.setdefault("days", {})
    for row in crawl or []:
        d = bing_date(row.get("Date"))
        if d:
            e = days.setdefault(d, {})
            for k, name in CRAWL_KEYS.items():
                if row.get(k) is not None:
                    e[name] = row[k]
    for row in traffic or []:
        d = bing_date(row.get("Date"))
        if d:
            e = days.setdefault(d, {})
            e["impressions"], e["clicks"] = row.get("Impressions"), row.get("Clicks")
    stats["days"] = dict(sorted(days.items())[-400:])
    stats["checked"] = today
    return stats


def stats_line(stats):
    """いちばん新しい登録ページ数と、7日前との差の一文"""
    rows = [(d, e) for d, e in stats.get("days", {}).items() if e.get("index") is not None]
    if not rows:
        return "Bing: 登録ページ数はまだ記録がありません"
    d, e = rows[-1]
    old = next((x for dd, x in reversed(rows) if dd <= (date.fromisoformat(d) - timedelta(days=7)).isoformat()), None)
    diff = f"(7日前から{e['index'] - old['index']:+,})" if old else ""
    return (f"Bing: {d} 時点の登録ページ {e['index']:,} 件{diff}・巡回 {e.get('crawled', 0):,} 件・"
            f"巡回エラー {e.get('errors', 0):,} 件")


def record_stats(key, base, path):
    stats = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    crawl = traffic = None
    try:
        crawl = call("GetCrawlStats", key, query={"siteUrl": base}).get("d")
    except Exception as e:
        print(f"Bing: 巡回の集計を取れませんでした({e})")
    try:
        traffic = call("GetRankAndTrafficStats", key, query={"siteUrl": base}).get("d")
    except Exception as e:
        print(f"Bing: 表示回数を取れませんでした({e})")
    if crawl is None and traffic is None:
        return
    merge_stats(stats, crawl, traffic, datetime.now(JST).date().isoformat())
    path.write_text(json.dumps(stats, ensure_ascii=False, indent=0), encoding="utf-8")
    print(stats_line(stats))


def main():
    key = os.environ.get("BING_API_KEY", "").strip()
    if not key:
        print("Bing: BING_API_KEY が設定されていないため、送りません")
        return 0
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    base = cfg["site"]["url"].rstrip("/")
    record_stats(key, base, ROOT / "data" / "bing_stats.json")   # 先に記録(送信が失敗しても記録は残す)
    sm = ROOT / "public" / "sitemap.xml"
    if not sm.exists():
        print("Bing: sitemap.xml がないため、送りません")
        return 0
    urls = re.findall(r"<loc>([^<]+)</loc>", sm.read_text(encoding="utf-8"))
    rec_path = ROOT / "data" / "bing_submit.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.exists() else {"sent": {}}
    today = datetime.now(JST).date().isoformat()
    watch = load_watch(base)
    check_urls(key, base, rec, today, watch)   # 先に、前に送ったURLが巡回されたかを調べて残す(送信が失敗しても記録は残す)
    rec_path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    try:
        q = call("GetUrlSubmissionQuota", key, query={"siteUrl": base}).get("d") or {}
        limit = min(int(q.get("DailyQuota", 0)), MAX_BATCH)
        print(f"Bing: 今日送れる数 {q.get('DailyQuota')} 件(今月の残り {q.get('MonthlyQuota')} 件)")
    except Exception as e:
        print(f"Bing: 送れる数を確認できませんでした({e})。今回は送りません")
        return 0
    todo = pick_urls(urls, rec["sent"], today, base, limit, cfg.get("holidays", []), {a: i for i, a in enumerate(cfg["areas"])},
                     first=watch_sends(watch, rec, today, base, urls))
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
