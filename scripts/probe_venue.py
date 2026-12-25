"""ライブ会場・テーマパークの周りに、楽天トラベルの宿が何軒あり、空きと料金がどうなっているかを調べる調査用のプログラム。

サイトのページや空室データは変えません。結果は data/probe_venue.json に保存します(件数と料金だけ。宿の名前・URLは保存しません)。
楽天APIの呼び出しは合計 約300〜500回(9か所 × 宿の一覧 + 2日 × 1人・2人)。2.5秒に1回のゆっくりした間隔で、20分ほどかかる。

確かめること:
  - 会場から 1km / 1.5km / 2km / 3km 以内に、宿が何軒あるか(どの半径にするかを決めるため)
  - 次の土曜(満室が多い日)と、その週の水曜に、1人・2人で空いている宿の数と、最安・中央の料金
  - 毎回の取得に、楽天APIを何回使うか(空室の取得の負担を見積もるため)
"""
import json
import math
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rakuten as rk  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
JST = timezone(timedelta(hours=9))
RADIUS = 3.0           # 楽天APIで指定できる半径の上限。距離ごとの数は、この中から計算する
RINGS = (1.0, 1.5, 2.0, 3.0)
MAX_PAGES = 12         # 1回の問い合わせで読むページ数の上限(30軒 × 12 = 360軒)

# 会場の位置(だいたいの中心)。調査用なので、本番の設定(config.json)には入れない
VENUES = {
    "tokyo-dome":   ("東京ドーム", 35.7056, 139.7519),
    "disney":       ("東京ディズニーリゾート", 35.6329, 139.8804),
    "usj":          ("ユニバーサル・スタジオ・ジャパン", 34.6654, 135.4323),
    "kyocera-dome": ("京セラドーム大阪", 34.6694, 135.4761),
    "saitama-arena": ("さいたまスーパーアリーナ", 35.8949, 139.6311),
    "shin-yokohama": ("日産スタジアム・横浜アリーナ(新横浜)", 35.5100, 139.6150),
    "minatomirai":  ("Kアリーナ横浜・ぴあアリーナMM(みなとみらい)", 35.4620, 139.6320),
    "nagoya-dome":  ("バンテリンドーム ナゴヤ", 35.1859, 136.9475),
    "fukuoka-dome": ("みずほPayPayドーム福岡", 33.5954, 130.3622),
}


def km(lat1, lng1, lat2, lng2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def pages(client, api, **params):
    """最後のページ(上限 MAX_PAGES)まで聞いて {施設番号: 宿}, 呼び出し回数, 読み切れたか を返す"""
    out, n, page = {}, 0, 1
    while True:
        n += 1
        try:
            data = client.call(api, hits=30, page=page, responseType="small", datumType=1, **params)
        except rk.NotFound:
            return out, n, True
        out.update(rk.split_hotels(data))
        last = rk.page_count(data)
        if page >= last:
            return out, n, True
        if page >= MAX_PAGES:
            return out, n, False
        page += 1


def dist_of(e, lat, lng):
    b = e.get("basic") or {}
    try:
        return km(lat, lng, float(b.get("latitude")), float(b.get("longitude")))
    except (TypeError, ValueError):
        return None


def min_total(e):
    t = [rk.to_int((r.get("charge") or {}).get("total")) for r in e.get("rooms", [])]
    t = [x for x in t if x]
    return min(t) if t else rk.to_int((e.get("basic") or {}).get("hotelMinCharge"))


def rings(hotels, lat, lng):
    ds = [dist_of(e, lat, lng) for e in hotels.values()]
    return {f"{r}km": sum(1 for d in ds if d is not None and d <= r) for r in RINGS}


def days(today):
    sat = today + timedelta(days=(5 - today.weekday()) % 7 + 7)   # 次の週末の土曜(満室が多い日)
    return [sat, sat - timedelta(days=3)]                            # と、その週の水曜(空きが多い日)


def main():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    app, key, aff = (os.environ.get("RAKUTEN_APP_ID", ""), os.environ.get("RAKUTEN_ACCESS_KEY", ""),
                     os.environ.get("RAKUTEN_AFFILIATE_ID", ""))
    if not app or not key:
        raise SystemExit("RAKUTEN_APP_ID と RAKUTEN_ACCESS_KEY が設定されていません")
    client = rk.Client(app, key, aff, referer=cfg["site"]["url"], base=cfg["api"]["base"], versions=cfg["api"]["versions"],
                       interval=2.5)   # 毎時の空室取得と同時に動くので、間隔を広くして楽天APIの上限(1秒1回)をこえないようにする
    want = [v for v in os.environ.get("PROBE_VENUES", "").split(",") if v] or list(VENUES)
    res = {"checked": datetime.now(JST).isoformat(timespec="minutes"), "venues": {}}
    for vk in want:
        label, lat, lng = VENUES[vk]
        geo = dict(latitude=lat, longitude=lng, searchRadius=RADIUS)
        allh, n_all, full = pages(client, "SimpleHotelSearch", **geo)
        v = {"label": label, "hotels": rings(allh, lat, lng), "hotels_calls": n_all, "hotels_complete": full, "days": {}}
        print(f"{label}: 宿 {v['hotels']}(楽天API {n_all}回{'' if full else '・上限で打ち切り'})")
        for d in days(datetime.now(JST).date()):
            for adults in (1, 2):
                base = dict(checkinDate=d.isoformat(), checkoutDate=(d + timedelta(days=1)).isoformat(),
                            adultNum=adults, roomNum=1, searchPattern=0)
                vac, n, full = pages(client, "VacantHotelSearch", **geo, **base)
                near = {no: e for no, e in vac.items() if (dist_of(e, lat, lng) or 99) <= 2.0}
                pr = sorted(p for p in (min_total(e) for e in near.values()) if p)
                v["days"][f"{d.isoformat()}_{adults}人"] = {
                    "vacant": rings(vac, lat, lng), "calls": n, "complete": full,
                    "price_2km_min": pr[0] if pr else None,
                    "price_2km_median": int(statistics.median(pr)) if pr else None,
                    "price_2km_under10000": sum(1 for p in pr if p < 10000),
                }
                print(f"  {d}({'土水'[d.weekday() != 5]}) {adults}人: 空き {v['days'][f'{d.isoformat()}_{adults}人']['vacant']}"
                      f" / 2km以内の最安 {pr[0] if pr else '-'}円・中央 {int(statistics.median(pr)) if pr else '-'}円"
                      f" / 楽天API {n}回{'' if full else '・上限で打ち切り'}")
        res["venues"][vk] = v
    res["api_calls"] = client.requests
    text = json.dumps(res, ensure_ascii=False, indent=1)
    if aff:
        text = text.replace(aff, "<ID>")
    (ROOT / "data" / "probe_venue.json").write_text(text, encoding="utf-8")
    print(f"楽天API 合計 {client.requests}回。data/probe_venue.json に保存しました")


if __name__ == "__main__":
    main()
