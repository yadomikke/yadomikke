"""空室の集め方を2通り試して、楽天APIの呼び出し回数と結果の一致を比べる調査用のプログラム。

サイトのページや空室データは変えません。結果は data/probe_area.json に保存します(URLは保存しません)。
楽天APIの呼び出しは合計 約150〜200回(4エリア × 2日)。

  方式A(いま): 宿の番号を15軒ずつ指定して「空きのある宿」を聞く
  方式B(試す): エリア(地区コード、または中心と半径)を指定して「空きのある宿」を30軒ずつ聞く
               返ってこなかった宿 = 満室 とみなせるので、満室の多い日ほど回数が少なくて済む
確かめること: 方式Bの回数が何分の1になるか / 方式Aで空きの宿を、方式Bでも取りこぼさないか
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rakuten as rk  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
JST = timezone(timedelta(hours=9))
AREAS = [a for a in os.environ.get("PROBE_AREAS", "").split(",") if a] or ["hakone", "atami", "kusatsu", "shimoda"]


def days(today):
    sat = today + timedelta(days=(5 - today.weekday()) % 7 + 7)   # 次の週末の土曜(満室が多い日)
    return [sat, sat - timedelta(days=3)]                            # と、その週の水曜(空きが多い日)


def min_total(e):
    t = [rk.to_int((r.get("charge") or {}).get("total")) for r in e.get("rooms", [])]
    t = [x for x in t if x]
    return min(t) if t else rk.to_int(e["basic"].get("hotelMinCharge"))


def pages(client, **params):
    """最後のページまで聞いて {施設番号: 宿}, 呼び出し回数 を返す"""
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


def main():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    app, key, aff = (os.environ.get("RAKUTEN_APP_ID", ""), os.environ.get("RAKUTEN_ACCESS_KEY", ""),
                     os.environ.get("RAKUTEN_AFFILIATE_ID", ""))
    if not app or not key:
        raise SystemExit("RAKUTEN_APP_ID と RAKUTEN_ACCESS_KEY が設定されていません")
    client = rk.Client(app, key, aff, referer=cfg["site"]["url"], base=cfg["api"]["base"], versions=cfg["api"]["versions"])
    hotels_all = json.loads((ROOT / "data" / "hotels.json").read_text(encoding="utf-8"))["areas"]
    tree = None
    res = {"areas": {}}
    tot = {"A": 0, "B": 0}
    for area in AREAS:
        a = cfg["areas"][area]
        hs = hotels_all.get(area, [])
        names = {h["no"]: h["name"] for h in hs}
        ours = set(names)
        # 方式Bで使う指定(地区コードの一覧、または中心と半径)
        if "lat" in a:
            specs = [dict(latitude=a["lat"], longitude=a["lng"], searchRadius=min(float(a.get("radius", 3.0)), 3.0), datumType=1)]
        else:
            det = a.get("detail", "auto")
            if det == "auto":
                if tree is None:
                    tree = client.call("GetAreaClass")
                det = rk.detail_codes_from_tree(tree, a["small"]) or [None]
            elif not isinstance(det, list):
                det = [det]
            specs = [dict(largeClassCode=a["large"], middleClassCode=a["middle"], smallClassCode=a["small"],
                          detailClassCode=dc) for dc in det]
        res["areas"][area] = {"hotels": len(ours), "days": {}, "specs": specs}
        print(f"{a['label']}: エリアの指定 {specs}")
        for d in days(datetime.now(JST).date()):
            base = dict(checkinDate=d.isoformat(), checkoutDate=(d + timedelta(days=1)).isoformat(), adultNum=2, roomNum=1)
            # 方式A
            va, na = {}, 0
            nos = sorted(ours)
            for i in range(0, len(nos), 15):
                got, n = pages(client, hotelNo=",".join(nos[i:i + 15]), **base)
                va.update(got)
                na += n
            # 方式B
            vb, nb = {}, 0
            for sp in specs:
                got, n = pages(client, **sp, **base)
                vb.update(got)
                nb += n
                print(f"  指定 {sp.get('detailClassCode', sp.get('smallClassCode', '半径'))}: {n}回で{len(got)}軒(一覧にある宿 {len(set(got) & ours)}軒・例 {sorted(got)[:5]})")
            sa, sb = set(va) & ours, set(vb)
            missing = sorted(sa - sb)          # 方式Aでは空き、方式Bでは出てこない(取りこぼし)
            extra = sorted((sb & ours) - sa)   # 方式Bだけで空き
            same = sa & sb
            diff_price = sum(1 for no in same if min_total(va[no]) != min_total(vb[no]))
            tot["A"] += na
            tot["B"] += nb
            res["areas"][area]["days"][d.isoformat()] = {
                "calls_A": na, "calls_B": nb, "vacant_A": len(sa), "vacant_B_ours": len(sb & ours),
                "vacant_B_outside": len(sb - ours), "missing_in_B": len(missing), "extra_in_B": len(extra),
                "price_differs": diff_price,
                "missing_examples": [names.get(no, no) for no in missing[:6]],
            }
            print(f"{a['label']} {d}: 方式A {na}回・空き{len(sa)}軒 / 方式B {nb}回・空き{len(sb & ours)}軒"
                  f"(一覧外{len(sb - ours)}軒) / Bの取りこぼし{len(missing)}軒・Bだけ{len(extra)}軒・料金ちがい{diff_price}軒")
    res["total_calls"] = tot
    res["api_calls"] = client.requests
    text = json.dumps(res, ensure_ascii=False, indent=1)
    if aff:
        text = text.replace(aff, "<ID>")
    (ROOT / "data" / "probe_area.json").write_text(text, encoding="utf-8")
    print(f"合計: 方式A {tot['A']}回 / 方式B {tot['B']}回。楽天API {client.requests}回。data/probe_area.json に保存しました")


if __name__ == "__main__":
    main()
