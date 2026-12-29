"""楽天トラベルAPIから空室データを集めて data/ に保存する。

使い方:
    python scripts/update.py                  # 通常実行(古い日付から順に更新)
    python scripts/update.py --budget-minutes 12
    python scripts/update.py --reprobe        # 「露天あり」の判定をやり直す

必要な環境変数(GitHubのSecretsに登録します):
    RAKUTEN_APP_ID        楽天ウェブサービスのアプリID
    RAKUTEN_ACCESS_KEY    同アクセスキー
    RAKUTEN_AFFILIATE_ID  楽天アフィリエイトID(これが無いと収益になりません)
"""
import argparse
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rakuten as rk  # noqa: E402
import scenes  # noqa: E402
import hotelfeat
import areastat  # noqa: E402

JST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent


def now():
    return datetime.now(JST)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def log(msg):
    print(f"[{now():%H:%M:%S}] {msg}", flush=True)


# ---- 宿の一覧(週1回だけ更新) ---------------------------------------

def _hotel_entry(no, b):
    return {
        "no": no,
        "name": b.get("hotelName", ""),
        "url": b.get("hotelInformationUrl", ""),
        "plan_url": b.get("planListUrl", ""),
        "review": b.get("reviewAverage"),
        "reviews": rk.to_int(b.get("reviewCount")),
        "address": (str(b.get("address1", "")) + str(b.get("address2", ""))),
        "station": b.get("nearestStation", ""),
        "image": b.get("hotelThumbnailUrl", ""),
        "image_l": b.get("hotelImageUrl", ""),
        "lat": b.get("latitude"),
        "lng": b.get("longitude"),
        "zip": b.get("postalCode", ""),
        "access": b.get("access", ""),
        "parking": b.get("parkingInformation", ""),
    }


def _search_pages(client, **params):
    """施設検索APIを最後のページまで呼んで、{施設番号: 宿} を返す"""
    hotels = {}
    page = 1
    while True:
        try:
            data = client.call("SimpleHotelSearch", hits=30, page=page, responseType="small", datumType=1, **params)
        except rk.NotFound:
            break
        for no, e in rk.split_hotels(data).items():
            hotels[no] = _hotel_entry(no, e["basic"])
        if page >= rk.page_count(data):
            break
        page += 1
    return hotels


def _search_area(client, large, middle, small, details):
    hotels = {}
    for dc in details:
        hotels.update(_search_pages(client, largeClassCode=large, middleClassCode=middle, smallClassCode=small, detailClassCode=dc))
    return hotels


def _search_radius(client, lat, lng, radius):
    """温泉街の中心(緯度・経度)から半径 radius km 以内の宿(楽天の地区が広すぎるエリア用)"""
    return _search_pages(client, latitude=lat, longitude=lng, searchRadius=min(float(radius), 3.0))


def discover_hotels(client, cfg, previous=None):
    """施設検索APIでエリア内の宿を集める。エリアのコードが違っていたら、名前から探し直す"""
    result = {}
    tree = None
    for key, area in cfg["areas"].items():
        if "lat" in area:
            # 位置+半径で決めるエリア(温泉街だけを対象にし、市街地のビジネスホテルを混ぜない)
            hotels = _search_radius(client, area["lat"], area["lng"], area.get("radius", 3.0))
            log(f"{area['label']}: 宿 {len(hotels)} 軒を取得(中心から半径{area.get('radius', 3.0)}km)")
            if not hotels and previous and previous.get(key):
                log(f"{area['label']}: 取得が空だったため、前回の一覧を使います")
                hotels = {h["no"]: h for h in previous[key]}
            result[key] = list(hotels.values())
            continue
        large, middle, small = area["large"], area["middle"], area["small"]
        for attempt in (1, 2):
            details = area.get("detail", "auto")
            if details == "auto" or attempt == 2:
                try:
                    if tree is None:
                        tree = client.call("GetAreaClass")
                    details = rk.detail_codes_from_tree(tree, small) or [None]
                except rk.NotFound:
                    details = [None]
            elif not isinstance(details, list):
                details = [details]
            hotels = _search_area(client, large, middle, small, details)
            if hotels or attempt == 2:
                break
            # 0軒だった: コードの間違いかもしれないので、名前(例: 熱海)から探し直す
            try:
                if tree is None:
                    tree = client.call("GetAreaClass")
                found = rk.find_small_by_name(tree, area.get("search_name") or area["label"])
            except rk.NotFound:
                found = None
            if not found:
                break
            large, middle, small = found
            log(f"{area['label']}: コードを {large}/{middle}/{small} に見直しました(configの値で0軒だったため)")
        log(f"{area['label']}: 宿 {len(hotels)} 軒を取得")
        if not hotels and previous and previous.get(key):
            log(f"{area['label']}: 取得が空だったため、前回の一覧を使います")
            hotels = {h["no"]: h for h in previous[key]}
        result[key] = list(hotels.values())
    return result


def _km(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


LIGHT_EXCLUDE = re.compile(r"ビジネスホテル|ルートイン|アパホテル|東横|コンフォートホテル|スーパーホテル|ドーミーイン|ステーションホテル|カプセル|ホステル")


def tidy_radius_areas(cfg, areas):
    """位置+半径のエリアを整える(楽天APIは使わない)。
    ・宿の位置が中心から半径より遠い宿を外す(半径を小さくしたときも、宿一覧の取り直しを待たずに効く)
    ・地区コードのエリア(伊東・熱海など)に入っている宿は外す(同じ宿を2つのエリアで数えない)
    変わったら True を返す"""
    coded = {h["no"] for k, lst in areas.items() if k in cfg["areas"] and "lat" not in cfg["areas"][k] for h in lst}
    changed = False
    for k, a in cfg["areas"].items():
        if "lat" not in a or k not in areas:
            continue
        r = float(a.get("radius", 3.0))
        keep = []
        for h in areas[k]:
            if h["no"] in coded:
                continue
            if a.get("light") and LIGHT_EXCLUDE.search(str(h.get("name", ""))):
                continue   # 追加した温泉地では、街のビジネスホテル・チェーンホテルは載せない(温泉地の宿を探す人向けのため)
            try:
                if _km(float(a["lat"]), float(a["lng"]), float(h.get("lat")), float(h.get("lng"))) > r:
                    continue
            except (TypeError, ValueError):
                pass
            keep.append(h)
        if len(keep) != len(areas[k]):
            log(f"{a['label']}: 宿 {len(areas[k])} → {len(keep)} 軒(半径{r}kmの外・ほかのエリアと重なる宿を除く)")
            areas[k] = keep
            changed = True
    return changed


def ensure_hotels(client, cfg, data_dir, force=False):
    path = data_dir / "hotels.json"
    cur = load_json(path, {})
    if not force and cur.get("updated"):
        age = now() - datetime.fromisoformat(cur["updated"])
        if age < timedelta(days=cfg["refresh"]["hotels_days"]) and cur.get("areas"):
            missing = [k for k in cfg["areas"] if k not in cur["areas"]]
            if not missing:
                if tidy_radius_areas(cfg, cur["areas"]):
                    save_json(path, cur)
                return cur
            # config.json に新しく足したエリアだけ、すぐに宿を集める(ほかのエリアは、いつもの周期で更新)
            log(f"新しいエリアの宿を集めます: {', '.join(cfg['areas'][k]['label'] for k in missing)}")
            sub = dict(cfg, areas={k: cfg["areas"][k] for k in missing})
            cur["areas"].update(discover_hotels(client, sub))
            tidy_radius_areas(cfg, cur["areas"])
            save_json(path, cur)
            return cur
    found = discover_hotels(client, cfg, cur.get("areas"))
    if not any(found.values()):
        if cur.get("areas"):
            log("宿一覧の取得結果が空だったため、前回の一覧を使います")
            return cur
        raise SystemExit("宿の一覧が取得できませんでした。エリアコードとAPIの設定を確認してください。")
    cur = {"updated": now().isoformat(timespec="seconds"), "areas": found}
    tidy_radius_areas(cfg, cur["areas"])
    save_json(path, cur)
    return cur


# ---- 空室の取得 -------------------------------------------------------

def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def room_total(room):
    return rk.to_int((room.get("charge") or {}).get("total"))


def cheapest(rooms, basic, adults):
    """1室(大人adults名)の合計の最安と、そのプランの予約ページ。
    部屋ごとの合計が無いときだけ、宿の最安料金(hotelMinCharge=大人1名あたり)×人数で見積もる。
    (以前は1名あたりの料金をそのまま2名1室の料金として載せていて、安く見えすぎていた)"""
    priced = [(room_total(r), r) for r in rooms if room_total(r)]
    if priced:
        p, r = min(priced, key=lambda x: x[0])
        return [p, r["basic"].get("reserveUrl") or basic.get("planListUrl", "")]
    per = rk.to_int(basic.get("hotelMinCharge"))
    if per:
        return [per * adults, basic.get("planListUrl", "")]
    return None


def fix_per_person_prices(state, adults):
    """一度だけ: 以前の取り方で「1名あたりの料金」のまま入っている最安(プラン一覧へのリンクのもの)を人数分にする。
    取り直せば正しい合計に置き換わるが、遠い日付は取り直しまで日がかかるため"""
    if state.get("price_fix"):
        return 0
    n = 0
    for days in state.get("cells", {}).values():
        for c in days.values():
            a = c.get("any")
            if a and a[0] and "PLAN" in (a[1] or ""):
                a[0] = a[0] * adults
                n += 1
    state["price_fix"] = 1
    return n


# 夕食付きのプランかどうか。楽天の withDinnerFlag(1=夕食付き)があればそれを使い、
# 無いときだけプラン名の言葉で判断する。1回の予約の金額が大きい「夕食付き」の料金も見せるため
DINNER_WORDS = ("2食", "２食", "二食", "夕朝食", "朝夕食", "夕食付", "夕・朝食", "夕食・朝食", "朝・夕食")
DINNER_SEEN = {"rooms": 0, "flag": 0, "hit": 0, "cells": 0}


def has_dinner(room):
    b = room.get("basic") or {}
    DINNER_SEEN["rooms"] += 1
    f = b.get("withDinnerFlag")
    if f not in (None, ""):
        DINNER_SEEN["flag"] += 1
        ok = str(f) == "1"
    else:
        t = str(b.get("planName") or "")
        ok = ("素泊" not in t and "夕食なし" not in t and any(w in t for w in DINNER_WORDS))
    if ok:
        DINNER_SEEN["hit"] += 1
    return ok


def matches(room, feat):
    text = " ".join(str(room["basic"].get(f, "")) for f in feat["fields"])
    return any(k in text for k in feat["keywords"])


_TREE = {}


def area_specs(client, area):
    """エリア全体を「空きのある宿だけ」で聞くときの指定(地区コードの一覧、または中心と半径)"""
    if "lat" in area:
        return [dict(latitude=area["lat"], longitude=area["lng"],
                     searchRadius=min(float(area.get("radius", 3.0)), 3.0), datumType=1)]
    det = area.get("detail", "auto")
    if det == "auto":
        if "t" not in _TREE:
            try:
                _TREE["t"] = client.call("GetAreaClass")
            except rk.NotFound:
                _TREE["t"] = None
        det = (rk.detail_codes_from_tree(_TREE["t"], area["small"]) if _TREE["t"] else None) or [None]
    elif not isinstance(det, list):
        det = [det]
    return [dict(largeClassCode=area["large"], middleClassCode=area["middle"], smallClassCode=area["small"],
                 detailClassCode=dc) for dc in det]


def _vacant_pages(client, **params):
    """空室検索を最後のページまで呼ぶ。戻り値: {施設番号: 宿}, 呼び出し回数"""
    out, n, page = {}, 0, 1
    while True:
        n += 1
        try:
            data = client.call("VacantHotelSearch", searchPattern=0, hits=30, page=page, responseType="small", **params)
        except rk.NotFound:
            break
        out.update(rk.split_hotels(data))
        if page >= rk.page_count(data):
            break
        page += 1
    return out, n


def vacant_by_hotel(client, active, base):
    """いままでの方法: 宿の番号を15軒ずつ指定して、その日に空きのある宿を聞く"""
    out, n = {}, 0
    for batch in chunks(active, 15):
        got, k = _vacant_pages(client, hotelNo=",".join(batch), **base)
        out.update(got)
        n += k
    return out, n


def vacant_by_area(client, area, active, base):
    """新しい方法: エリア全体を指定して、空きのある宿だけを30軒ずつ聞く(返ってこない宿は満室)。
    満室の宿の分だけ問い合わせが減る(2026年12月の比較調査で、回数は約4分の1・結果は同じ)。
    取れなかったときは None"""
    wanted = set(active)
    out, n = {}, 0
    try:
        for sp in area_specs(client, area):
            got, k = _vacant_pages(client, **sp, **base)
            out.update(got)
            n += k
    except rk.ApiError as e:
        log(f"{area.get('label', '')}: エリアでの空室検索ができませんでした({e})。宿ごとの方法で取ります")
        return None, n
    return {no: e for no, e in out.items() if no in wanted}, n


def find_vacant(client, cfg, area_key, active, base, check):
    """その日に空きのある宿を探す。check はエリアごとの「新しい方法を使ってよいか」の記録(state["area_check"][エリア])。
    - その日まだ確かめていない: 両方の方法で取り、結果が完全に同じなら、その日は新しい方法を使う(違えば使わない)
    - 確かめて同じだった: 新しい方法だけ(回数が少ないときだけ)
    - 違った: いままでの方法だけ
    戻り値: {施設番号: 宿}, 使った方法の説明"""
    area = cfg["areas"][area_key]
    today = now().date().isoformat()
    if check.get("d") != today:
        va, na = vacant_by_area(client, area, active, base)
        vh, nh = vacant_by_hotel(client, active, base)
        ok = va is not None and set(va) == set(vh)
        check.clear()
        check.update({"d": today, "ok": ok, "area_calls": na, "hotel_calls": nh})
        if not ok and va is not None:
            miss = sorted(set(vh) - set(va))[:5]
            log(f"{area['label']}: エリアでの検索と結果が違いました(エリアで取りこぼし {len(set(vh) - set(va))}軒 例 {miss}・"
                f"エリアだけ {len(set(va) - set(vh))}軒)。今日は宿ごとの方法で取ります")
        return vh, f"照合(エリア{na}回・宿ごと{nh}回・{'一致' if ok else '不一致'})"
    if check.get("ok") and check.get("area_calls", 0) <= check.get("hotel_calls", 0):
        va, na = vacant_by_area(client, area, active, base)
        if va is not None:
            return va, f"エリア{na}回"
        check["ok"] = False
    vh, nh = vacant_by_hotel(client, active, base)
    return vh, f"宿ごと{nh}回"


def fetch_date(client, cfg, active, day, light=frozenset(), vacant=None):
    """1日ぶんの空室を取る。戻り値: {施設番号: セル}, {施設番号: 判定メモ}"""
    s = cfg["search"]
    base = dict(
        checkinDate=day.isoformat(),
        checkoutDate=(day + timedelta(days=s["nights"])).isoformat(),
        adultNum=s["adults"], roomNum=1,
    )

    # 手順A: 「その日に空きのある宿」を絞る(呼び出し側がエリア単位で取っていれば、それを使う)
    if vacant is None:
        vacant, _ = vacant_by_hotel(client, active, base)

    cells, notes = {}, {}
    for no in active:
        if no not in vacant:
            cells[no] = {"s": "f"}
            continue

        if no in light:
            # 宿そのものの条件だけで載せる宿は、部屋の細かい確認(手順B)を省く
            cell = {"s": "v"}
            any_ = cheapest(vacant[no]["rooms"], vacant[no]["basic"], s["adults"])
            if any_:
                cell["any"] = any_
            cells[no] = cell
            continue

        # 手順B: 空きのある宿だけ、部屋・プラン単位で細かく見る
        rooms = []
        for page in range(1, s["max_pages"] + 1):
            try:
                data = client.call("VacantHotelSearch", hotelNo=no, searchPattern=1,
                                   hits=30, page=page, responseType="small", **base)
            except rk.NotFound:
                break
            rooms += rk.split_hotels(data).get(no, {"rooms": []})["rooms"]
            if page >= rk.page_count(data):
                break
        if not rooms:
            rooms = vacant[no]["rooms"]

        cell = {"s": "v"}
        any_ = cheapest(rooms + vacant[no]["rooms"], vacant[no]["basic"], s["adults"])
        if any_:
            cell["any"] = any_

        # 夕食付きのプランの最安(料金だけ。予約リンクは宿・日付の予約ページと同じなので持たない)
        dn = [room_total(r) for r in rooms if room_total(r) and has_dinner(r)]
        if dn:
            cell["d"] = min(dn)
            DINNER_SEEN["cells"] += 1

        feats = {}
        for fname, feat in cfg["features"].items():
            hit = [(room_total(r), r) for r in rooms if matches(r, feat) and room_total(r)]
            if hit:
                p, r = min(hit, key=lambda x: x[0])
                # プラン名で判定する条件(記念日・カップルなど)は、部屋名ではなくプラン名を残す(何のプランかが分かるように)
                nm = r["basic"].get("planName") if "planName" in feat["fields"] else r["basic"].get("roomName")
                feats[fname] = [p, r["basic"].get("reserveUrl", ""), nm or r["basic"].get("roomName", "")]
        if feats:
            cell["f"] = feats
        cells[no] = cell
        notes[no] = {"rooms_seen": len(rooms), "features": list(feats)}
    return cells, notes


def fetch_adults(client, cfg, active, day, adults, area_key=None, check=None):
    """大人の人数を変えて、その日に空きのある宿と最安(1室の合計)だけを取る(手順Aのみ・部屋の細かい確認はしない)。
    戻り値: {施設番号: [1室の合計の最安, その部屋名]}"""
    s = cfg["search"]
    base = dict(checkinDate=day.isoformat(), checkoutDate=(day + timedelta(days=s["nights"])).isoformat(),
                adultNum=adults, roomNum=1)
    out = {}
    got = None
    # その日の照合で、エリアでの検索が宿ごとの方法と同じ結果だったエリアだけ、エリアで取る(照合はここではしない)
    if area_key and check and check.get("d") == now().date().isoformat() and check.get("ok") \
            and check.get("area_calls", 0) <= check.get("hotel_calls", 0):
        got, _ = vacant_by_area(client, cfg["areas"][area_key], active, base)
    if got is None:
        got, _ = vacant_by_hotel(client, active, base)
    for no, e in got.items():
        priced = [(room_total(r), r) for r in e["rooms"] if room_total(r)]
        if priced:
            p, r = min(priced, key=lambda x: x[0])
            out[no] = [p, r["basic"].get("roomName", "")]
        else:
            out[no] = [None, ""]
    return out


ADULTS_AHEAD = 14          # 人数を変えた取得: 今週末のほかに、この日数先までの連休・年末年始・土曜と休日の前日も取る
ADULTS_EXTRA_HOURS = 24    # 今週末以外の日の取り直しの間隔(負担をおさえるため長め)


def adults_units(cfg, state, today):
    """人数を変えた取得のうち、取り直しが必要な (人数, エリア, 日付)。
    今週末の金・土は8時間ごと。ほかに、14日先までの連休・年末年始・休日の前日は24時間ごと
    (「家族3人で泊まれる宿は?」を日付ページでも答えられるように)"""
    s = cfg["search"]
    hours = float(s.get("extra_adults_hours", 8))
    sc = {x["slug"]: x["dates"] for x in scenes.all_scenes(cfg, today)}
    wk = list(sc.get("shumatsu", []))
    hol = set(cfg.get("holidays", []))
    ex = set()
    for k in ("raishu", "renkyu", "renkyu2", "nenmatsu"):
        ex |= set(sc.get(k, []))
    for i in range(ADULTS_AHEAD + 1):
        d = today + timedelta(days=i)
        if d.weekday() == 5 or (d + timedelta(days=1)).isoformat() in hol:
            ex.add(d)
    ex = sorted(d for d in ex if d not in wk and today <= d <= today + timedelta(days=ADULTS_AHEAD))
    out = []
    for a in s.get("extra_adults", []):
        for dates, h in ((wk, hours), (ex, ADULTS_EXTRA_HOURS)):
            for d in dates:
                for area in cfg["areas"]:
                    got = state.get("adults", {}).get(str(a), {}).get(area, {}).get(d.isoformat(), {}).get("t")
                    if got is None or (now() - datetime.fromisoformat(got)).total_seconds() / 3600 >= h:
                        out.append((a, area, d))
    return out


# ---- ライブ会場・テーマパークの周りのホテル(data/venues.json) -------------------
# 会場の位置から半径 radius km 以内で「空きのある宿」だけを聞く(1人・2人)。部屋の細かい確認はしない(軽い取り方)。
# 温泉地の state.json とは別のファイルに置く(state.json を大きくしないため)
#   venues.json = {"hotels": {施設番号: {name, review, reviews, lat, lng, station, url}},
#                  "v": {会場: {日付: {"t": 取得日時, "1": {施設番号: 1室の最安}, "2": {...}}}}}

def venue_hours(vs, off):
    if off <= vs.get("near_days", 7):
        return vs.get("near_hours", 8)
    if off <= vs.get("mid_days", 31):
        return vs.get("mid_hours", 24)
    return vs.get("far_hours", 48)


EVENT_AHEAD = 183        # 公演の日(data/events.json)は、この日数先まで取る(チケットの当選が分かった時点で宿を探し始める人のため)
EVENT_HOURS = 72         # ふだんの範囲(days_ahead)より先の公演の日の、取り直しの間隔


def event_dates(cfg, events, today):
    """{会場: {日付, …}}: 公演の日と、その前の日(遠くから来る人の前泊)。今日から EVENT_AHEAD 日先まで"""
    out = {}
    for e in (events or {}).get("events", []):
        vk = e.get("venue")
        if vk not in cfg.get("venues", {}):
            continue
        try:
            d = date.fromisoformat(str(e.get("date", "")))
        except ValueError:
            continue
        for x in (d - timedelta(days=1), d):
            if today <= x <= today + timedelta(days=EVENT_AHEAD):
                out.setdefault(vk, set()).add(x)
    return out


def venue_units(cfg, vdata, today, events=None):
    """取り直しが必要な (会場, 日付) を、古い順(まだ取っていない日付・近い日付が先)に並べる。
    ふだんは days_ahead 日先まで。公演の日とその前の日は、半年先まで(間隔は長め)"""
    vs = cfg.get("venue_search") or {}
    ahead = int(vs.get("days_ahead", 60))
    evd = event_dates(cfg, events, today)
    plan = []
    for vk in cfg.get("venues", {}):
        got = vdata.get("v", {}).get(vk, {})
        cand = [today + timedelta(days=off) for off in range(ahead)]
        cand += sorted(d for d in evd.get(vk, ()) if (d - today).days >= ahead)
        for d in cand:
            off = (d - today).days
            t = (got.get(d.isoformat()) or {}).get("t")
            far = off >= ahead
            if t is None:
                score = (2.0 if far else 3.0) - off / 1000
            else:
                score = (now() - datetime.fromisoformat(t)).total_seconds() / 3600 / (EVENT_HOURS if far else venue_hours(vs, off))
            if score >= 1:
                plan.append((score, vk, d))
    plan.sort(key=lambda x: -x[0])
    return [(vk, d) for _, vk, d in plan]


def fetch_venue(client, cfg, venue, day, adults):
    """会場の周りで、その日に空きのある宿と最安(1室の合計)。戻り値: {施設番号: 料金}, {施設番号: 宿の情報}"""
    base = dict(checkinDate=day.isoformat(), checkoutDate=(day + timedelta(days=cfg["search"]["nights"])).isoformat(),
                adultNum=adults, roomNum=1, latitude=venue["lat"], longitude=venue["lng"],
                searchRadius=min(float(venue.get("radius", 1.5)), 3.0), datumType=1)
    got, _ = _vacant_pages(client, **base)
    prices, info = {}, {}
    for no, e in got.items():
        t = [room_total(r) for r in e["rooms"] if room_total(r)]
        p = min(t) if t else rk.to_int(e["basic"].get("hotelMinCharge"))
        if not p:
            continue
        prices[no] = p
        b = e["basic"]
        info[no] = {"name": b.get("hotelName", ""), "review": b.get("reviewAverage"), "reviews": rk.to_int(b.get("reviewCount")),
                    "lat": b.get("latitude"), "lng": b.get("longitude"), "station": b.get("nearestStation", ""),
                    "url": b.get("hotelInformationUrl", ""), "img": b.get("hotelThumbnailUrl", ""),
                    "access": str(b.get("access") or "")[:120]}
    return prices, info


def update_venues(client, cfg, data_dir, today, deadline):
    if not cfg.get("venues"):
        return
    path = data_dir / "venues.json"
    vdata = load_json(path, {})
    vdata.setdefault("hotels", {})
    vdata.setdefault("v", {})
    keep = today.isoformat()
    vdata["v"] = {vk: {d: x for d, x in dd.items() if d >= keep} for vk, dd in vdata["v"].items() if vk in cfg["venues"]}
    units = venue_units(cfg, vdata, today, load_json(data_dir / "events.json", {}))
    adults = (cfg.get("venue_search") or {}).get("adults", [1, 2])
    done = 0
    for vk, day in units:
        if time.time() > deadline:
            log(f"会場の周りのホテルは、残り{len(units) - done}件を次回に回します")
            break
        v = cfg["venues"][vk]
        rec = {"t": now().isoformat(timespec="seconds")}
        for a in adults:
            prices, info = fetch_venue(client, cfg, v, day, a)
            rec[str(a)] = prices
            vdata["hotels"].update(info)
        vdata["v"].setdefault(vk, {})[day.isoformat()] = rec
        done += 1
        if done % 10 == 0:
            save_json(path, vdata)
        log(f"{v['label']} {day}: " + " / ".join(f"{a}人 空き{len(rec[str(a)])}軒" for a in adults) + f" (累計API {client.requests}回)")
    used = {no for dd in vdata["v"].values() for x in dd.values() for a in adults for no in x.get(str(a), {})}
    vdata["hotels"] = {no: h for no, h in vdata["hotels"].items() if no in used}
    vdata["updated"] = now().isoformat(timespec="seconds")
    save_json(path, vdata)


# ---- 宿の詳細(大浴場・貸切風呂・客室数・口コミ点数など) ----------------------
DETAIL_REFRESH_DAYS = 30


def enrich_hotels(client, hotels, data_dir, deadline, cap):
    """施設詳細APIで、宿ごとの設備・客室数・口コミ点数を取り、data/hotel_detail.json に貯める。
    1回の実行で取りすぎないよう cap 軒までにし、まだ取っていない宿を優先する。"""
    path = data_dir / "hotel_detail.json"
    detail = load_json(path, {})
    nos = [h["no"] for lst in hotels["areas"].values() for h in lst]
    cutoff = (now() - timedelta(days=DETAIL_REFRESH_DAYS)).isoformat(timespec="seconds")
    todo = [no for no in nos if no not in detail]
    todo += sorted((no for no in nos if no in detail and detail[no].get("stamp", "") < cutoff),
                   key=lambda no: detail[no].get("stamp", ""))
    todo = todo[:cap]
    if not todo:
        return detail
    log(f"宿の詳細を取得します: {len(todo)}軒(未取得の残り {sum(1 for n in nos if n not in detail)}軒)")
    got = 0
    for no in todo:
        if time.time() > deadline:
            break
        try:
            data = client.call("HotelDetailSearch", hotelNo=no, responseType="large", datumType=1)
        except rk.NotFound:
            detail[no] = {"stamp": now().isoformat(timespec="seconds"), "none": True}
            continue
        parts = rk.parse_detail(data)
        d = hotelfeat.compact(parts)
        d["stamp"] = now().isoformat(timespec="seconds")
        detail[no] = d
        got += 1
        if got % 20 == 0:
            save_json(path, detail)
    save_json(path, detail)
    log(f"宿の詳細を {got}軒ぶん保存しました")
    return detail


# ---- 優先順位 ---------------------------------------------------------

def target_hours(cfg, offset, extra=False):
    """何時間ごとに取り直すか。今日・明日は短く、年末年始など通常の範囲の外の日付は長く"""
    r = cfg["refresh"]
    if extra:
        return r.get("extra_hours", r["far_hours"])
    if offset <= r.get("soon_days", -1):
        return r["soon_hours"]
    if offset <= r["near_days"]:
        return r["near_hours"]
    if offset <= r["mid_days"]:
        return r["mid_hours"]
    return r["far_hours"]


def pick_units(cfg, state, today):
    """更新が必要な「エリア×日付」を、古い順(緊急度の高い順)に並べる"""
    plan = []
    holidays = set(cfg.get("holidays", []))
    # 土曜・祝日の前日と、来週末・連休・年末年始・クリスマスの日は、AIへの質問が多い。
    # まだ一度も取れていなければ、少し古くなっただけの近い日付より先に取る(取れていないと、その日程のページを検索に出せないため)
    busy = {d for sc in scenes.all_scenes(cfg, today) if sc["slug"] != "shumatsu" for d in sc["dates"]}
    def is_busy(d):
        return d.weekday() == 5 or (d + timedelta(days=1)).isoformat() in holidays or d in busy
    for area in cfg["areas"]:
        cand = [today + timedelta(days=off) for off in range(scenes.area_days(cfg, area))]
        extra = set(scenes.extra_dates(cfg, today, area))  # 年末年始など、先の日程(日付別ページ用)も取得する(間隔は長め)
        cand += sorted(extra)
        fetched = state["fetched_by"].get(area, {})
        for d in cand:
            off = (d - today).days
            got = fetched.get(d.isoformat())
            if got is None:
                # まだ一度も取っていない日付。とても古くなった日付(目安の1.3倍以上)の更新を先に済ませ、
                # そのあとは、少し古くなっただけの日付より先に、近い日付から順に埋める
                # (以前は最後に回していたため、更新が追いつかない間は、先の日付がいつまでも取れなかった)
                score = 1.3 - off / 1000
                if is_busy(d):
                    score = 2.5 - off / 1000
                if cfg["areas"][area].get("light"):
                    # 軽い取り方のエリア(宿全体の空きだけ・問い合わせが少ない)は、まだ1日も取れていないと
                    # ページに何も出せないので、最優先で埋める
                    score = 3.0 - off / 1000
            else:
                age = (now() - datetime.fromisoformat(got)).total_seconds() / 3600
                score = age / target_hours(cfg, off, d in extra)
            if score >= 1 or got is None:
                plan.append((score, area, d))
    plan.sort(key=lambda x: -x[0])
    return [(a, d) for _, a, d in plan]


# ---- 履歴の記録 -------------------------------------------------------
# 過去にさかのぼって集めることはできないため、取得のたびに少しずつ貯めます。
#   trans[エリア/特徴][先の日数の区分] = [前回◯でなかった数, そのうち今回◯になった数, 前回◯だった数, そのうち今回◯でなくなった数]
#   daily[観測日][エリア/特徴][宿泊日] = [◯の軒数, 最安値]
#   price[施設番号][特徴] = {"min": [料金, 宿泊日, 観測日], "max": [...]}
MAX_GAP_HOURS = 72   # 前回の取得から間が空きすぎた比較は数えない
KEEP_DAYS = 400


def new_stats(today):
    return {"since": today.isoformat(), "runs": 0, "obs": 0, "trans": {}, "daily": {}, "price": {}}


def cell_ok(cell, feat):
    """None=比較できない / True=◯ / False=◯でない(満室・△)"""
    if not cell:
        return None
    if cell.get("s") == "f":
        return False
    return feat in cell.get("f", {})


def lead_bucket(lead):
    return str(min(max(lead, 0) // 7, 5))


def record_stats(stats, cfg, day, today, old, new, known, gap_hours, obs_day, area=""):
    """1日ぶんの取得結果を履歴に加える。
    old: {施設番号: 前回のセル} / new: {施設番号: 今回のセル} / known: {特徴: {その特徴を持つと判定済みの施設番号}}"""
    b = lead_bucket((day - today).days)
    od = obs_day.isoformat()
    comparable = gap_hours is not None and gap_hours <= MAX_GAP_HOURS
    for feat in cfg["features"]:
        sk = f"{area}/{feat}" if area else feat   # 履歴は「エリア/特徴」ごとに分けて貯める
        tr = stats["trans"].setdefault(sk, {}).setdefault(b, [0, 0, 0, 0])
        n_ok, low = 0, None
        for no, cell in new.items():
            if no not in known.get(feat, ()):
                continue
            now_ok = cell_ok(cell, feat)
            stats["obs"] += 1
            prev = cell_ok(old.get(no), feat)
            if comparable and prev is not None:
                if prev is False:
                    tr[0] += 1
                    tr[1] += 1 if now_ok else 0
                else:
                    tr[2] += 1
                    tr[3] += 0 if now_ok else 1
            if now_ok:
                n_ok += 1
                p = cell["f"][feat][0]
                low = p if low is None else min(low, p)
                pr = stats["price"].setdefault(no, {}).setdefault(feat, {})
                if "min" not in pr or p < pr["min"][0]:
                    pr["min"] = [p, day.isoformat(), od]
                if "max" not in pr or p > pr["max"][0]:
                    pr["max"] = [p, day.isoformat(), od]
        stats["daily"].setdefault(od, {}).setdefault(sk, {})[day.isoformat()] = [n_ok, low]


# ---- 空きの動き(きのうから空きが出た宿・空きが戻りやすい宿・何日前に埋まるか) ----
#   state["changes"]          = [{"no", "a"(エリア), "d"(宿泊日), "at"(気づいた日時), "p"(最安値)}...] 直近の「満→空き」
#   stats["hotel_moves"][施設] = [前回満室だった回数, そこから空きが出た回数, 前回空きだった回数, そこから満室になった回数]
#   stats["fill_lead"][エリア][何日前] = [前回空きだった数, そこから満室になった数, 前回からの経過時間の合計]
CHANGE_KEEP_HOURS = 72
POPULAR_MIN_REVIEWS = 20   # build.py と同じ値(口コミがこの件数以上の宿は、宿ページ用に空き状況を取り続ける)


def record_moves(state, stats, area, day, today, old, new, gap_hours, at):
    """前回の取得と比べて、満室⇔空きの入れ替わりを記録する(間が空きすぎた比較は数えない)"""
    if gap_hours is None or gap_hours > MAX_GAP_HOURS:
        return
    lead = str(max((day - today).days, 0))
    stats.setdefault("moves_since", today.isoformat())
    hm = stats.setdefault("hotel_moves", {})
    fl = stats.setdefault("fill_lead", {}).setdefault(area, {}).setdefault(lead, [0, 0, 0.0])
    ch = state.setdefault("changes", [])
    for no, cell in new.items():
        o = old.get(no)
        if not o or not cell:
            continue
        was_v, is_v = o.get("s") == "v", cell.get("s") == "v"
        m = hm.setdefault(no, [0, 0, 0, 0])
        if not was_v:
            m[0] += 1
            if is_v:
                m[1] += 1
                price = (cell.get("any") or [None])[0]
                ch.append({"no": no, "a": area, "d": day.isoformat(), "at": at, "p": price})
        else:
            m[2] += 1
            fl[0] += 1
            fl[2] = round(fl[2] + gap_hours, 2)
            if not is_v:
                m[3] += 1
                fl[1] += 1


def prune_changes(state, now_dt, today):
    cut = (now_dt - timedelta(hours=CHANGE_KEEP_HOURS)).isoformat(timespec="seconds")
    keep = today.isoformat()
    state["changes"] = [c for c in state.get("changes", []) if c["at"] >= cut and c["d"] >= keep]


def prune_stats(stats, today):
    cut = (today - timedelta(days=KEEP_DAYS)).isoformat()
    stats["daily"] = {k: v for k, v in stats["daily"].items() if k >= cut}
    if "area_daily" in stats:
        stats["area_daily"] = {k: v for k, v in stats["area_daily"].items() if k >= cut}
    if "night_daily" in stats:
        stats["night_daily"] = {k: v for k, v in stats["night_daily"].items() if k >= cut}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-minutes", type=float, default=25)
    ap.add_argument("--reprobe", action="store_true")
    ap.add_argument("--refresh-hotels", action="store_true")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    args = ap.parse_args()

    cfg = load_json(args.config, None)
    if cfg is None:
        raise SystemExit("config.json が見つかりません")
    data_dir = Path(args.data_dir)
    scenes.load_area_events(cfg, data_dir)   # 温泉地のイベントの日(花火大会など)も、先の日付まで空室を取る

    app_id = os.environ.get("RAKUTEN_APP_ID", "").strip()
    access_key = os.environ.get("RAKUTEN_ACCESS_KEY", "").strip()
    affiliate_id = os.environ.get("RAKUTEN_AFFILIATE_ID", "").strip()
    if not app_id or not access_key:
        raise SystemExit("RAKUTEN_APP_ID と RAKUTEN_ACCESS_KEY が設定されていません(手順書のStep 4を参照)")
    if not affiliate_id:
        log("注意: RAKUTEN_AFFILIATE_ID が未設定です。このままではリンクが収益になりません")

    # サイトを作る側(build.py)が使えるように、アフィリエイトIDを保存する(リンクに入る公開情報です)
    save_json(data_dir / "site_meta.json", {"affiliate_id": affiliate_id})
    client = rk.Client(app_id, access_key, affiliate_id,
                       referer=cfg["site"]["url"], base=cfg["api"]["base"],
                       versions=cfg["api"]["versions"])
    deadline = time.time() + args.budget_minutes * 60
    today = now().date()

    try:
        hotels = ensure_hotels(client, cfg, data_dir, force=args.refresh_hotels)
        state = load_json(data_dir / "state.json", {})
        state.setdefault("cells", {})
        state.pop("fetched", None)          # 旧形式(エリア別でない)は使わない
        state.setdefault("fetched_by", {})  # fetched_by[エリア][日付] = 取得した日時
        state.setdefault("meta", {})
        state.setdefault("adults", {})      # adults[人数][エリア][日付] = {"t": 取得日時, "v": {施設番号: [1室の最安, 部屋名]}}
        state.setdefault("area_check", {})  # area_check[エリア] = その日、エリアでの検索が宿ごとの方法と同じ結果だったか
        fixed = fix_per_person_prices(state, cfg["search"]["adults"])
        if fixed:
            print(f"以前の1名あたりの最安を2名分に直した: {fixed}件")
        if args.reprobe:
            state["meta"] = {}
        stats = load_json(data_dir / "stats.json", None) or new_stats(today)
        for k, v in new_stats(today).items():
            stats.setdefault(k, v)

        # 過去の日付を捨てる
        keep = today.isoformat()
        state["fetched_by"] = {a: {d: t for d, t in fd.items() if d >= keep} for a, fd in state["fetched_by"].items()}
        for no in list(state["cells"]):
            state["cells"][no] = {d: c for d, c in state["cells"][no].items() if d >= keep}
        for a in list(state["adults"]):
            state["adults"][a] = {ar: {d: v for d, v in dd.items() if d >= keep} for ar, dd in state["adults"][a].items()}

        area_nos = {a: sorted({h["no"] for h in hotels["areas"].get(a, [])}) for a in cfg["areas"]}
        excluded = {str(x) for x in cfg["exclude"]}
        probe = cfg["search"]["probe_checks"]

        # 宿の詳細(大浴場など)を、1回に最大60軒ずつ貯める。最初の数回で全宿ぶんがそろう
        detail = enrich_hotels(client, hotels, data_dir, min(deadline, time.time() + 300), cap=60)
        hotel_hit = set().union(*hotelfeat.matched_nos(hotels["areas"], detail).values())

        room_feats = [f for f, v in cfg["features"].items() if not v.get("hotel")]

        def fchecks(m, f):
            """部屋・プラン単位の条件ごとの、確認した回数。あとから足した条件は0から数える(既存の条件は今までの回数)"""
            n = (m.get("fchecks") or {}).get(f)
            if n is None:
                n = m.get("checks", 0) if not cfg["features"][f].get("probe_checks") else 0
            return n

        def needs_probe(m):
            return any(fchecks(m, f) < int(cfg["features"][f].get("probe_checks", probe)) for f in room_feats)

        def is_room_active(no):
            if no in excluded:
                return False
            m = state["meta"].get(no, {})
            return bool(m.get("seen")) or needs_probe(m) or no in {str(x) for x in cfg["force_include"]}

        # 口コミの多い宿は、条件に当てはまらなくても空き状況を取る(宿ページを作るため。宿全体の空きと最安だけなので軽い)
        popular = {h["no"] for lst in hotels["areas"].values() for h in lst
                   if (h.get("reviews") or 0) >= POPULAR_MIN_REVIEWS}

        def is_active(no):
            # 部屋名での判定が済んだ宿に加え、宿そのものの条件(大浴場など)に当てはまる宿・口コミの多い宿も、空き状況を取る
            return is_room_active(no) or ((no in hotel_hit or no in popular) and no not in excluded)

        # 3名など、人数を変えた空き(今週末の金・土は8時間ごと、14日先までの連休・休日の前日は24時間ごと。手順Aのみで軽い)。1回の更新で最大10分まで
        ad_deadline = min(deadline, time.time() + 600)
        for a, area, day in adults_units(cfg, state, today):
            if time.time() > ad_deadline:
                log("人数を変えた取得は、残りを次回に回します")
                break
            active = [n for n in area_nos[area] if is_active(n)]
            if not active:
                continue
            got = fetch_adults(client, cfg, active, day, a, area, state["area_check"].get(area))
            state["adults"].setdefault(str(a), {}).setdefault(area, {})[day.isoformat()] = {
                "t": now().isoformat(timespec="seconds"), "v": got}
            save_json(data_dir / "state.json", state)
            log(f"{cfg['areas'][area]['label']} {day} 大人{a}名: 対象{len(active)}軒中 空きあり{len(got)}軒 (累計API {client.requests}回)")

        # ライブ会場・テーマパークの周りのホテル(1回の更新で最大 max_minutes 分まで)
        update_venues(client, cfg, data_dir, today,
                      min(deadline, time.time() + 60 * float((cfg.get("venue_search") or {}).get("max_minutes", 8))))

        units = pick_units(cfg, state, today)
        if not units:
            log("すべて最新です。更新は不要です")
            return
        log(f"更新対象 {len(units)} 件(エリア×日付) / 制限時間 {args.budget_minutes:g} 分")

        done = 0
        for area, day in units:
            if time.time() > deadline:
                log("制限時間に達したので、残りは次回に回します")
                break
            all_nos = area_nos[area]
            active = [n for n in all_nos if is_active(n)]
            if not active:
                continue
            light = {n for n in active if not is_room_active(n)}   # 部屋単位の確認が不要な宿(宿全体の空きと最安だけ取る)
            # まだ条件(客室露天など)が見つかっていない宿の「お試しの確認」は、1日1回まで(同じ日のほかの日付は宿全体の空きだけ)。
            # 確認の回数がそろうまで数日に分かれるが、毎回の部屋の確認が減り、更新待ちの日付を早く埋められる
            today_s = today.isoformat()
            force = {str(x) for x in cfg["force_include"]}
            light |= {n for n in active if not state["meta"].get(n, {}).get("seen") and n not in force
                      and state["meta"].get(n, {}).get("probed") == today_s}
            if cfg["areas"][area].get("light"):
                # 軽い取り方のエリア: 部屋・プランは見ない(宿全体の空きと最安だけ)。更新の負担をおさえるため
                light = set(active)
            s_ = cfg["search"]
            vbase = dict(checkinDate=day.isoformat(), checkoutDate=(day + timedelta(days=s_["nights"])).isoformat(),
                         adultNum=s_["adults"], roomNum=1)
            req0 = client.requests
            vacant, how = find_vacant(client, cfg, area, active, vbase, state["area_check"].setdefault(area, {}))
            calls_a = client.requests - req0
            cells, notes = fetch_date(client, cfg, active, day, light, vacant=vacant)
            dk = day.isoformat()
            fetched = state["fetched_by"].setdefault(area, {})
            old = {no: state["cells"].get(no, {}).get(dk) for no in cells}
            prev_t = fetched.get(dk)
            gap = ((now() - datetime.fromisoformat(prev_t)).total_seconds() / 3600) if prev_t else None
            known = {f: {no for no in all_nos if state["meta"].get(no, {}).get("seen", {}).get(f)}
                     | {str(x) for x in cfg["force_include"]} for f in cfg["features"]}
            record_stats(stats, cfg, day, today, old, cells, known, gap, now().date(), area)
            record_moves(state, stats, area, day, today, old, cells, gap, now().isoformat(timespec="seconds"))
            for no, cell in cells.items():
                state["cells"].setdefault(no, {})[day.isoformat()] = cell
            for no, note in notes.items():
                m = state["meta"].setdefault(no, {"checks": 0, "seen": {}})
                if note["rooms_seen"]:
                    fc = {f: fchecks(m, f) + 1 for f in room_feats}
                    m["checks"] += 1
                    m["fchecks"] = fc
                    if not m.get("seen"):
                        m["probed"] = today_s
                for f in note["features"]:
                    m["seen"][f] = True
            fetched[dk] = now().isoformat(timespec="seconds")
            save_json(data_dir / "state.json", state)  # 1日ごとに保存(途中で止まっても無駄にならない)
            save_json(data_dir / "stats.json", stats)
            done += 1
            n_ok = sum(1 for c in cells.values() if c["s"] == "v")
            log(f"{cfg['areas'][area]['label']} {day} 完了: 対象{len(active)}軒中 空きあり{n_ok}軒 "
                f"(空き探し{calls_a}回:{how} / 累計API {client.requests}回)")

        prune_changes(state, now(), today)
        # その日のエリアごとのまとめ(月別レポートの材料)。同じ日のうちは、最後の更新の値で上書きする
        stats.setdefault("area_daily", {})[today.isoformat()] = areastat.snapshot(cfg, hotels, state, today)
        stats.setdefault("night_daily", {})[today.isoformat()] = areastat.night_snapshot(cfg, hotels, state, today)
        state["updated"] = now().isoformat(timespec="seconds")
        save_json(data_dir / "state.json", state)
        if done:
            stats["runs"] += 1
            prune_stats(stats, today)
            save_json(data_dir / "stats.json", stats)
        log(f"{done} 件(エリア×日付)を更新しました")
        log(f"夕食付きプランの判定: 部屋・プラン{DINNER_SEEN['rooms']}件中 楽天の夕食フラグあり{DINNER_SEEN['flag']}件・"
            f"夕食付き{DINNER_SEEN['hit']}件 / 夕食付きの料金を記録した宿×日付 {DINNER_SEEN['cells']}件")
    except rk.AuthError as e:
        raise SystemExit(
            f"APIの認証エラーです: {e}\n"
            "→ アプリID/アクセスキーの貼り間違い、または「許可するWebサイト」の設定を確認してください。"
        )
    except rk.ApiError as e:
        raise SystemExit(f"楽天APIでエラーが続きました: {e}")


if __name__ == "__main__":
    main()
