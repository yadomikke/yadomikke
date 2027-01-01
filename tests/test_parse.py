"""楽天APIの応答を模したダミーデータで、読み取りと判定ロジックを確認する。
実行: python3 -I tests/test_parse.py   (ネットワーク不要)
"""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import rakuten as rk  # noqa: E402
import update as up  # noqa: E402


def room(name, cls, total, url):
    return [{"roomBasicInfo": {"roomClass": cls, "roomName": name, "reserveUrl": url, "planName": "プラン"}},
            {"dailyCharge": {"stayDate": "2026-12-05", "total": total, "rakutenCharge": total // 2}}]


# 旧形式(formatVersion=1)風 / 新形式(formatVersion=2)風の2種類
V1 = {"pagingInfo": {"pageCount": 1}, "hotels": [
    {"hotel": [{"hotelBasicInfo": {"hotelNo": 111, "hotelName": "旅館A", "hotelMinCharge": 20000,
                                   "planListUrl": "https://a/plan"}},
               {"roomInfo": room("和室10畳", "和室", 30000, "https://a/r1")}
               ]},
    {"hotel": [{"hotelBasicInfo": {"hotelNo": 222, "hotelName": "旅館B"}},
               {"roomInfo": room("露天風呂付き和洋室", "和洋室", 88000, "https://b/r1")},
               {"roomInfo": room("露天風呂付き特別室", "特別室", 66000, "https://b/r2")},
               ]},
]}
V2 = {"pagingInfo": {"pageCount": 1}, "hotels": [
    [{"hotelBasicInfo": {"hotelNo": 111, "hotelName": "旅館A"}},
     {"roomInfo": [{"roomBasicInfo": {"roomClass": "和室", "roomName": "和室10畳", "reserveUrl": "https://a/r1"},
                    "dailyCharge": {"total": 30000}}]}],
    [{"hotelBasicInfo": {"hotelNo": 222, "hotelName": "旅館B"}},
     {"roomInfo": [{"roomBasicInfo": {"roomClass": "和洋室", "roomName": "露天風呂付き和洋室", "reserveUrl": "https://b/r1"},
                    "dailyCharge": {"total": 88000}}]}],
]}

AREA_V1 = {"areaClasses": {"largeClasses": [{"largeClass": [
    {"largeClassCode": "japan"},
    {"middleClasses": [{"middleClass": [
        {"middleClassCode": "kanagawa"},
        {"smallClasses": [
            {"smallClass": [{"smallClassCode": "hakone"},
                            {"detailClasses": [{"detailClass": {"detailClassCode": "A"}},
                                               {"detailClass": {"detailClassCode": "B"}}]}]},
            {"smallClass": [{"smallClassCode": "odawara"},
                            {"detailClasses": [{"detailClass": {"detailClassCode": "X"}}]}]},
        ]}]}]}]}]}}
AREA_V2 = {"areaClasses": [{"largeClassCode": "japan", "middleClasses": [
    {"middleClassCode": "kanagawa", "smallClasses": [
        {"smallClassCode": "odawara", "detailClasses": [{"detailClassCode": "X"}]},
        {"smallClassCode": "hakone", "detailClasses": [{"detailClassCode": "A"}, {"detailClassCode": "B"}]},
        {"smallClassCode": "yugawara", "detailClasses": [{"detailClassCode": "Y"}]}]}]}]}


class Fake:
    """Clientの代わり。部屋単位の検索(searchPattern=1)にはV1を返す"""
    def __init__(self, data_a, data_b):
        self.a, self.b, self.requests = data_a, data_b, 0

    def call(self, api, **p):
        self.requests += 1
        if p.get("searchPattern") == 1:
            no = str(p["hotelNo"])
            hs = [h for h in self.b["hotels"] if no in str(h)]
            return {"pagingInfo": {"pageCount": 1}, "hotels": hs}
        return self.a


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        sys.exit(1)


for label, data in (("旧形式", V1), ("新形式", V2)):
    r = rk.split_hotels(data)
    check(set(r) == {"111", "222"}, f"{label}: 宿を2軒読み取れる")
    check(len(r["222"]["rooms"]) >= 1 and r["222"]["rooms"][0]["charge"]["total"] in (88000, 66000),
          f"{label}: 部屋と料金が対になる")

check(rk.detail_codes_from_tree(AREA_V1, "hakone") == ["A", "B"], "地区コード(旧形式): 箱根の細区分だけ取れる")
check(rk.detail_codes_from_tree(AREA_V2, "hakone") == ["A", "B"], "地区コード(新形式): 他の地区が混ざらない")

cfg = up.load_json(ROOT / "config.json", None)
fake = Fake(V1, V1)
cells, notes = up.fetch_date(fake, cfg, ["111", "222", "333"], date(2026, 12, 5))
check(cells["333"] == {"s": "f"}, "空きの無い宿は「満」になる")
check(cells["111"]["s"] == "v" and "f" not in cells["111"], "露天なしの空き宿は「△」(特徴なし)")
check(cells["222"]["f"]["roten"][0] == 66000, "露天の部屋が複数あれば最安を採用")
check(cells["222"]["f"]["roten"][1] == "https://b/r2", "最安の部屋の予約URLを使う")


# エリア単位の空室検索: 宿ごとの方法と照らし合わせてから使う
class AreaFake:
    def __init__(self, area_hotels):
        self.area_hotels, self.requests, self.log = area_hotels, 0, []

    def call(self, api, **p):
        self.requests += 1
        self.log.append("hotel" if "hotelNo" in p else "area")
        nos = [int(x) for x in str(p["hotelNo"]).split(",")] if "hotelNo" in p else self.area_hotels
        hs = [[{"hotelBasicInfo": {"hotelNo": n, "hotelMinCharge": 10000}}] for n in nos if n in (111, 222, 999)]
        if not hs:
            raise rk.NotFound(404, "not_found", "x")
        return {"pagingInfo": {"pageCount": 1}, "hotels": hs}


_ca = {"areas": {"x": {"label": "X", "lat": 35.0, "lng": 139.0, "radius": 2}}}
_base = dict(checkinDate="2026-12-05", checkoutDate="2026-12-06", adultNum=2, roomNum=1)
_act = ["111", "222", "333"]
f1, chk = AreaFake([111, 222, 999, 444]), {}
v1, how1 = up.find_vacant(f1, _ca, "x", _act, _base, chk)
v2, how2 = up.find_vacant(f1, _ca, "x", _act, _base, chk)
check(set(v1) == set(v2) == {"111", "222"} and chk["ok"] is True and "照合" in how1 and how2.startswith("エリア")
      and f1.log[-1] == "area" and "999" not in v2,
      "エリアでの空室検索: 1回目は照合し、同じ結果なら2回目からはエリアだけで取る(一覧にない宿は捨てる)")
f2, chk2 = AreaFake([111]), {}
up.find_vacant(f2, _ca, "x", _act, _base, chk2)
v3, how3 = up.find_vacant(f2, _ca, "x", _act, _base, chk2)
check(chk2["ok"] is False and set(v3) == {"111", "222"} and how3.startswith("宿ごと") and f2.log[-1] == "hotel",
      "エリアでの検索が宿を取りこぼしたら、その日は宿ごとの方法に戻す")


# Bing へのURL送信: 送る順番と、APIキーをログに出さないこと
import bing_submit as bs  # noqa: E402
import io  # noqa: E402
import urllib.error  # noqa: E402
_B = "https://e.x"
_urls = [_B + "/", _B + "/hotel/1/", _B + "/hakone-roten/", _B + "/hakone-roten/shumatsu/", _B + "/konya/"]
_sent = {_B + "/": "2026-11-20", _B + "/konya/": "2026-11-30"}
_p = bs.pick_urls(_urls, _sent, "2026-12-01", _B, 10)
check(_p == [_B + "/", _B + "/hakone-roten/shumatsu/", _B + "/hakone-roten/", _B + "/hotel/1/"]
      and bs.pick_urls(_urls, _sent, "2026-12-01", _B, 2) == _p[:2] and bs.pick_urls(_urls, _sent, "2026-12-01", _B, 0) == [],
      "Bing: まだ送っていないページを、日付ページ(年末年始・連休・今週末)→浅い順で送り、宿のページは後回し。大事なページは7日ごとに送り直す。1日の上限まで")
_u2 = [_B + "/hakone/renkyu2/", _B + "/hakone/2027-01-30/", _B + "/hakone/christmas/", _B + "/hakone/2026-12-19/",
       _B + "/hakone/2026-12-12/", _B + "/hakone/2026-12-05/", _B + "/hakone-roten/nenmatsu/", _B + "/hakone/"]
_u2 += [_B + "/hakone/2026-12-24/", _B + "/hakone/raishumatsu/"]
_p2 = bs.pick_urls(_u2, {_B + "/hakone-roten/nenmatsu/": "2026-12-03", _B + "/hakone/": "2026-12-08"}, "2026-12-11", _B, 100)
check(_p2 == [_B + "/hakone-roten/nenmatsu/", _B + "/hakone/renkyu2/", _B + "/hakone/2026-12-19/", _B + "/hakone/raishumatsu/", _B + "/hakone/christmas/",
              _B + "/hakone/2026-12-24/", _B + "/hakone/2027-01-30/"],
      "Bing: 温泉地の連休のまとめページを先に。土曜日・祝日の前日などの日付ページ(来週末・クリスマスを含む)は、先の日付でも近い日から優先して送る。近すぎる日付・過ぎた日付は送らない。見出しを変える前に送った日程のページは1回だけ送り直す")
check(_B + "/hakone-roten/nenmatsu/" not in bs.pick_urls(_u2, {_B + "/hakone-roten/nenmatsu/": "2026-12-09"}, "2026-12-11", _B, 100),
      "Bing: 見出しを変えたあとに送ったページは、送り直さない")
_u3 = [_B + "/hakone/2026-12-23/", _B + "/hakone/2026-12-25/", _B + "/hakone/2026-12-26/", _B + "/hakone/2026-12-24/",
       _B + "/hakone/2027-01-21/", _B + "/hakone/2027-01-16/", _B + "/hakone/2027-01-10/"]
check(bs.pick_urls(_u3, {}, "2026-12-14", _B, 100, ["2027-01-11"])
      == [_B + "/hakone/2026-12-24/", _B + "/hakone/2026-12-26/", _B + "/hakone/2027-01-10/", _B + "/hakone/2027-01-16/",
          _B + "/hakone/2026-12-23/", _B + "/hakone/2026-12-25/", _B + "/hakone/2027-01-21/"],
      "Bing: 泊まる人が多い日(土曜日・祝日の前日・イブ・大晦日)の日付ページは、先の日付でもすべて先に送り、平日はそのあと(2週間以内→それより先)")
_u4 = [_B + "/hakone/2026-12-19/", _B + "/2026-12-19/", _B + "/raishumatsu/", _B + "/2026-12-12/"]
check(bs.pick_urls(_u4, {}, "2026-12-11", _B, 100) == [_B + "/raishumatsu/", _B + "/2026-12-19/", _B + "/hakone/2026-12-19/"],
      "Bing: 全国の日付ページ(/2026-12-19/)も日付ページとして扱い、同じ日ならエリアのページより先に送る。全国の来週末ページは最初")
_ord = {"hakone": 0, "atami": 1, "gero": 2}
_u5 = [_B + "/gero/2026-12-19/", _B + "/hakone/2026-12-26/", _B + "/atami/2026-12-19/", _B + "/hakone/2026-12-19/", _B + "/gero-roten/nenmatsu/", _B + "/hakone-roten/nenmatsu/"]
check(bs.pick_urls(_u5, {}, "2026-12-11", _B, 100, (), _ord)
      == [_B + "/hakone/2026-12-19/", _B + "/atami/2026-12-19/", _B + "/gero/2026-12-19/", _B + "/hakone/2026-12-26/",
          _B + "/hakone-roten/nenmatsu/", _B + "/gero-roten/nenmatsu/"],
      "Bing: 同じ日付・同じ日程なら、人気の温泉地(config.json の並びで先)を先に送る")
_ord7 = {a: i for i, a in enumerate(["hakone"] + [f"a{i}" for i in range(30)] + ["zao"])}
_u7 = [_B + "/zao/2026-12-19/", _B + "/hakone/2027-01-30/", _B + "/hakone-sauna/2026-12-19/", _B + "/hakone-roten/2026-12-19/", _B + "/hakone/renkyu2/"]
check(bs.pick_urls(_u7, {}, "2026-12-11", _B, 100, (), _ord7)
      == [_B + "/hakone/renkyu2/", _B + "/hakone-roten/2026-12-19/", _B + "/hakone/2027-01-30/", _B + "/zao/2026-12-19/", _B + "/hakone-sauna/2026-12-19/"],
      "Bing: 人気の温泉地(上位25)の日付ページは、先の日付でもほかの温泉地より先に。条件×日付は露天・記念日・子連れ・ペットだけを優先し、ほかの条件は後回し")
_u6 = [_B + "/", _B + "/shumatsu/", _B + "/hakone/", _B + "/privacy/"] + [_B + f"/hakone/2027-01-{d:02d}/" for d in range(16, 31)]
_s6 = {_B + "/": "2026-12-01", _B + "/shumatsu/": "2026-12-02", _B + "/hakone/": "2026-12-01", _B + "/privacy/": "2026-12-01"}
_p6 = bs.pick_urls(_u6, _s6, "2026-12-11", _B, 5)
check(_p6[:2] == [_B + "/", _B + "/shumatsu/"] and _B + "/hakone/" not in _p6 and _B + "/privacy/" not in _p6 and len(_p6) == 5,
      "Bing: トップ・全国の日程ページの7日ごとの送り直しは、新しいページが多くても毎日先に送る(温泉地・説明のページは枠が余ったら)")
_rc = {"sent": {_B + "/2026-12-26/": "2026-12-05", _B + "/hakone/2026-12-26/": "2026-12-05", _B + "/hakone/": "2026-12-04",
                _B + "/hotel/1/": "2026-12-03", _B + "/hakone/2027-01-09/": "2026-12-10", _B + "/atami/2026-12-26/": "2026-12-06"},
       "check": {_B + "/atami/2026-12-26/": {"sent": "2026-12-06", "checked": "2026-12-10", "crawled": None}}}
_pc = bs.pick_checks(_rc, "2026-12-11", _B, 10)
check(set(_pc) == {_B + "/2026-12-26/", _B + "/hakone/2026-12-26/", _B + "/hakone/", _B + "/hotel/1/"} and len(_pc) == 4
      and bs.pick_checks(_rc, "2026-12-11", _B, 2) == [_pc[0], _pc[1]] and bs.url_kind(_pc[0], _B) != bs.url_kind(_pc[1], _B),
      "Bing: 巡回の確認は、送ってから2〜30日のURLを分け方ごとに順番に調べる(送ったばかり・3日以内に調べたものは除く)")
_rc["check"] = {_B + "/2026-12-26/": {"sent": "2026-12-05", "checked": "2026-12-11", "crawled": "2026-12-07"},
                _B + "/hakone/2026-12-26/": {"sent": "2026-12-05", "checked": "2026-12-11", "crawled": None}}
check(bs.check_line(_rc, _B) == "Bing: 送ったURLの巡回 全国の日付ページ 1/1件・送ってから約2日、温泉地の日付ページ 0/1件"
      and bs.safe_date("/Date(-62135596800000)/") is None and bs.safe_date("/Date(1765497600000)/") == "2025-12-12"
      and _B + "/2026-12-26/" not in bs.pick_checks(_rc, "2026-12-15", _B, 10),
      "Bing: 巡回の確認の結果を分け方ごとにまとめる。巡回していない日付(0001年)は空にする。巡回済みのURLは調べ直さない")
_u7 = [_B + "/hakone-roten/christmas/", _B + "/atami/christmas/", _B + "/2026-12-31/", _B + "/hakone/christmas/", _B + "/gero/2026-12-19/", _B + "/2026-12-24/"]
check(bs.pick_urls(_u7, {}, "2026-12-11", _B, 100, (), _ord)
      == [_B + "/2026-12-24/", _B + "/2026-12-31/", _B + "/gero/2026-12-19/", _B + "/hakone/christmas/", _B + "/atami/christmas/", _B + "/hakone-roten/christmas/"],
      "Bing: 全国の日付ページ(泊まる人が多い日)は温泉地ごとのページより先。クリスマスは温泉地のページ → 温泉地×条件のページの順")
_u8 = [_B + "/hakone-roten/2027-01-09/", _B + "/gero/2026-12-26/", _B + "/hakone/2026-12-22/", _B + "/hakone/2026-12-19/", _B + "/2026-12-19/"]
check(bs.pick_urls(_u8, {}, "2026-12-11", _B, 100, (), _ord)
      == [_B + "/2026-12-19/", _B + "/hakone/2026-12-19/", _B + "/gero/2026-12-26/", _B + "/hakone/2026-12-22/", _B + "/hakone-roten/2027-01-09/"],
      "Bing: 2週間より先の温泉地×条件の日付ページは、温泉地の日付ページ(泊まる人が多い日・2週間以内の平日)のあとに送る")
_u9 = [_B + "/hakone-roten/2026-12-19/", _B + "/gero/2026-12-24/", _B + "/hakone/2026-12-19/", _B + "/hakone-roten/2027-01-09/", _B + "/hakone/2027-01-09/", _B + "/renkyu2/"]
check(bs.pick_urls(_u9, {}, "2026-12-11", _B, 100, (), _ord)
      == [_B + "/renkyu2/", _B + "/hakone/2026-12-19/", _B + "/hakone-roten/2026-12-19/", _B + "/gero/2026-12-24/", _B + "/hakone/2027-01-09/", _B + "/hakone-roten/2027-01-09/"],
      "Bing: 2週間以内の条件×日付のページは、同じ日の温泉地の日付ページのすぐあとに送る。全国の連休(成人の日など)のページは最初")
_u10 = [_B + "/hakone/2026-12-19/", _B + "/privacy/", _B + "/shisu/", _B + "/column/chokuzen/", _B + "/stats/", _B + "/hakone/"]
_p10 = bs.pick_urls(_u10, {}, "2026-12-11", _B, 100)
check(set(_p10[:3]) == {_B + "/shisu/", _B + "/column/chokuzen/", _B + "/stats/"} and _p10[-1] == _B + "/privacy/"
      and bs.is_core(_B + "/column/chokuzen/", _B),
      "Bing: 独自データのページ(空室指数・統計・相場・空きが出た宿・コラム)は、トップと同じく最優先で送り、7日ごとに送り直す")
import scenes as _sc  # noqa: E402
_ex = _sc.extra_dates({"search": {"days_ahead": 21}, "holidays": ["2027-01-11", "2027-02-11"], "areas": {}}, date(2026, 12, 14))
check(date(2027, 1, 23) in _ex and date(2027, 2, 10) in _ex and date(2027, 2, 20) in _ex and date(2027, 2, 27) not in _ex
      and date(2027, 1, 22) not in _ex and date(2027, 1, 10) in _ex,
      "空室の取得: 土曜日・祝日の前日は、70日先まで取る(平日は取らない)")


def _bad_open(req, timeout=30):
    raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b'{"Message": "invalid key SECRETKEY123"}'))


_orig = bs.urllib.request.urlopen
bs.urllib.request.urlopen = _bad_open
try:
    bs.call("GetUrlSubmissionQuota", "SECRETKEY123", query={"siteUrl": _B})
    _msg = ""
except RuntimeError as e:
    _msg = str(e)
finally:
    bs.urllib.request.urlopen = _orig
check("SECRETKEY123" not in _msg and "<KEY>" in _msg and "400" in _msg, "Bing: エラーの説明にAPIキーが混ざっても、伏せ字にして伝える")

# 楽天から空・壊れた返事が来ても止まらず、問い合わせ直す
class FakeResp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def run_client(bodies):
    calls = []

    def fake_urlopen(req, timeout=30):
        calls.append(1)
        return FakeResp(bodies[len(calls) - 1])

    orig_open, orig_sleep = rk.urllib.request.urlopen, rk.time.sleep
    rk.urllib.request.urlopen, rk.time.sleep = fake_urlopen, lambda s: None
    try:
        c = rk.Client("app", "key", interval=0)
        try:
            return c.call("VacantHotelSearch", hotelNo=1), len(calls)
        except rk.ApiError as e:
            return e, len(calls)
    finally:
        rk.urllib.request.urlopen, rk.time.sleep = orig_open, orig_sleep


got, n = run_client([b"", b"\xff", b'{"hotels": []}'])
check(got == {"hotels": []} and n == 3, "空や壊れた返事のあとは、問い合わせ直して正しい返事を使う")
got, n = run_client([b""] * 4)
check(isinstance(got, rk.ApiError) and n == 4, "空の返事が続くときは、4回で諦めて楽天側のエラーとして扱う")
# 最安料金: 部屋ごとの1室合計を優先し、無いときだけ「1名あたりの最安×人数」で見積もる(1名あたりをそのまま2名1室にしない)
_e = rk.split_hotels(V1)["111"]
check(up.cheapest(_e["rooms"], _e["basic"], 2) == [30000, "https://a/r1"], "最安は部屋の1室合計(30,000円)を使う")
check(up.cheapest([], _e["basic"], 2) == [40000, "https://a/plan"], "部屋の料金が無いときは、1名あたり20,000円×2名=40,000円")
check(up.cheapest([], {}, 2) is None, "料金がまったく無いときは載せない")
_st = {"cells": {"1": {"2026-12-05": {"s": "v", "any": [2400, "https://x/?f_flg%3DPLAN"]},
                       "2026-12-06": {"s": "v", "any": [30000, "https://x/reserve"]}}}}
check(up.fix_per_person_prices(_st, 2) == 1 and _st["cells"]["1"]["2026-12-05"]["any"][0] == 4800
      and _st["cells"]["1"]["2026-12-06"]["any"][0] == 30000, "以前の1名あたりの最安(プラン一覧リンク)だけを2名分に直す")
check(up.fix_per_person_prices(_st, 2) == 0 and _st["cells"]["1"]["2026-12-05"]["any"][0] == 4800, "直すのは一度だけ")

# Bing の登録状況の記録(登録ページ数・巡回・表示回数を日ごとにまとめる)
check(bs.bing_date("/Date(1796169600000-0800)/") == "2026-12-02" and bs.bing_date("x") is None, "Bing: 日付の書式を日本時間の日付に直す")
_st = bs.merge_stats({}, [{"Date": "/Date(1795564800000)/", "InIndex": 70, "CrawledPages": 50, "CrawlErrors": 1},
                          {"Date": "/Date(1796169600000)/", "InIndex": 77, "CrawledPages": 120, "CrawlErrors": 2}],
                     [{"Date": "/Date(1796169600000)/", "Impressions": 30, "Clicks": 2}], "2026-12-03")
check(_st["days"]["2026-12-02"] == {"index": 77, "crawled": 120, "errors": 2, "impressions": 30, "clicks": 2}
      and _st["checked"] == "2026-12-03", "Bing: 登録ページ数・巡回・エラー・表示回数を日ごとに記録する")
check(bs.stats_line(_st) == "Bing: 2026-12-02 時点の登録ページ 77 件(7日前から+7)・巡回 120 件・巡回エラー 2 件",
      "Bing: 最新の登録ページ数と、7日前との差を表示する")
check(bs.stats_line({}) .startswith("Bing: 登録ページ数はまだ"), "Bing: 記録がないときも止まらない")

# 夕食付きプランの判定(楽天の夕食フラグを優先。無いときだけプラン名で判断)
_r = lambda **b: {"basic": b}
check(up.has_dinner(_r(withDinnerFlag=1, planName="素泊まり")) and not up.has_dinner(_r(withDinnerFlag=0, planName="1泊2食付き")),
      "夕食付き: 楽天の夕食フラグがあればそれを使う")
check(up.has_dinner(_r(planName="【1泊2食付】会席プラン")) and up.has_dinner(_r(planName="夕朝食付きスタンダード"))
      and not up.has_dinner(_r(planName="素泊まり(2食なし)")) and not up.has_dinner(_r(planName="朝食付きプラン")),
      "夕食付き: フラグが無いときはプラン名で判断する(素泊まり・朝食のみは含めない)")

# ライブ会場・テーマパークの周りのホテル
import build as _bv  # noqa: E402
import venue_pages as _vp  # noqa: E402
from datetime import date as _vd, timedelta as _vt
_vcfg = {"venues": {"x": {"label": "Xドーム", "lat": 35.0, "lng": 139.0, "radius": 1.0}}, "venue_search": {"days_ahead": 5}}
_vtd = up.now().date()
_vdata = {"v": {"x": {_vtd.isoformat(): {"t": up.now().isoformat(timespec="seconds"), "1": {}, "2": {}},
                      (_vtd + _vt(days=1)).isoformat(): {"t": (up.now() - _vt(hours=30)).isoformat(timespec="seconds")}}}}
_vu = up.venue_units(_vcfg, _vdata, _vtd)
check([d for _, d in _vu] == [_vtd + _vt(days=1), _vtd + _vt(days=2), _vtd + _vt(days=3), _vtd + _vt(days=4)],
      "会場の取得: とても古くなった日付(30時間前・近い日付は8時間ごと)→まだ取っていない日付の順。取ったばかりの日付は取り直さない")
_vv = dict(_vcfg["venues"]["x"], key="x")
_vh = {"1": {"name": "近い宿", "lat": 35.001, "lng": 139.0}, "2": {"name": "遠い宿", "lat": 35.05, "lng": 139.0},
       "3": {"name": "中くらいの宿", "lat": 35.005, "lng": 139.0, "station": "水道橋"}}
_vrows = _vp.rows_for(_bv, _vv, {"hotels": _vh, "v": {"x": {"2027-01-09": {"1": {"1": 8000, "2": 5000, "3": 6000}, "2": {"3": 12000}}}}}, "2027-01-09")
_vs = _vp.sum_sentence(_bv, _vv, _vd(2027, 1, 9), _vrows, set(), {"t": "2027-01-05T10:00:00+09:00"})
check([r[1] for r in _vrows] == ["1", "3"] and _vp.day_sum(_vrows) == (2, 6000, 1, 12000)
      and "1人なら2軒(最安¥6,000〜)" in _vs and "2人なら1軒(2人1室の最安¥12,000〜)" in _vs and "近い宿・中くらいの宿" in _vs
      and _vp.station_txt(_vh["3"]) == "水道橋駅" and _vp.walk_txt(0.4) == "約0.4km(徒歩約5分)",
      "会場のページ: 範囲(半径)の外の宿は載せない・近い順・答えの1文に1人と2人の軒数と最安・宿名")

# 泊まる日が近づいた日付ページの送り直し(12/26のChatGPTテストを受けて)
_ord = {"hakone": 0, "atami": 1, "far": 40}
_nu = [_B + x for x in ["/hakone/2027-01-09/", "/hakone/2027-01-05/", "/hakone-roten/2027-01-09/", "/hakone-bekkan/2027-01-09/",
                        "/far/2027-01-09/", "/hakone/2027-02-20/", "/atami/2026-12-28/", "/atami/2027-01-09/", "/new/"]]
_ns = {u: "2026-12-10" for u in _nu[:-1]}
_ns[_B + "/atami/2027-01-09/"] = "2026-12-24"
_np = bs.pick_urls(_nu, _ns, "2026-12-26", _B, 100, holidays=(), order=_ord)
check(_np[:3] == [_B + "/hakone/2027-01-09/", _B + "/hakone-roten/2027-01-09/", _B + "/hakone/2027-01-05/"]
      and _B + "/far/2027-01-09/" not in _np and _B + "/hakone-bekkan/2027-01-09/" not in _np
      and _B + "/hakone/2027-02-20/" not in _np and _B + "/atami/2026-12-28/" not in _np and _B + "/atami/2027-01-09/" not in _np
      and _B + "/new/" in _np
      and bs.pick_urls(_nu, _ns, "2026-12-26", _B, 4, order=_ord) == [_B + "/hakone/2027-01-09/", _B + "/new/"],   # 送り直しは送信枠の4分の1まで
      "Bingの送り直し: 3〜21日先の人気の温泉地の日付ページ(よく聞かれる条件を含む)を、7日たったら送り直す(土曜日など→近い日付の順)")

_vrows2 = [(0.2, "1", {"name": "近い宿", "review": "4.2", "reviews": 500}, 9000, 15000),
           (0.6, "2", {"name": "安い宿", "review": "4.9", "reviews": 5}, 4000, None),
           (0.9, "3", {"name": "評判の宿", "review": "4.6", "reviews": 800, "access": "JR水道橋駅西口より徒歩3分。地下鉄からも近い"}, 12000, 11000)]
_vpk = {lab: (r[1], note) for lab, r, note in _vp.picks(_vrows2)}
check(_vpk == {"会場にいちばん近い": ("1", "約0.2km・徒歩約3分"), "1人でいちばん安い": ("2", "1人 ¥4,000〜"),
               "2人でいちばん安い": ("3", "2人1室 ¥11,000〜"), "口コミの評価が高い": ("3", "★4.6(800件)")}
      and _vp.access_txt(_vrows2[2][2]) == "JR水道橋駅西口より徒歩3分",
      "会場の日付ページ: 選び方別のおすすめ(近い・1人で安い・2人で安い・口コミは30件以上の宿から)と、アクセスの短い文")

# 公演の日(data/events.json): 半年先まで、公演の日と前の日を取る
_ecfg = {"venues": {"x": {"label": "Xドーム", "lat": 35.0, "lng": 139.0}}, "venue_search": {"days_ahead": 5}}
_ev = {"events": [{"venue": "x", "date": (_vtd + _vt(days=100)).isoformat(), "name": "冬の公演"},
                  {"venue": "x", "date": (_vtd + _vt(days=300)).isoformat(), "name": "遠すぎる公演"},
                  {"venue": "zz", "date": (_vtd + _vt(days=20)).isoformat(), "name": "知らない会場"}]}
_eu = [d for _, d in up.venue_units(_ecfg, {"v": {}}, _vtd, _ev)]
check(_eu[:5] == [_vtd + _vt(days=i) for i in range(5)] and _eu[5:] == [_vtd + _vt(days=99), _vtd + _vt(days=100)]
      and up.event_dates(_ecfg, _ev, _vtd) == {"x": {_vtd + _vt(days=99), _vtd + _vt(days=100)}},
      "公演の日: ふだんの範囲より先でも、公演の日と前の日(前泊)を取る(半年より先・知らない会場は取らない。ふだんの日付が先)")
check(_vp.ev_label(["とても長い公演の名前がここに入りますとても長い公演の名前"], 10) == "とても長い公演の名前…"
      and _vp.ev_label(["A", "B"]) == "Aほか" and _vp.ev_label([]) == "",
      "公演の日のページ: 見出しに添える公演名は短く(複数なら「ほか」)")

# 温泉地のイベント(花火大会・祭り・桜まつり): data/events.json の area のある行
import scenes as _sc
import tempfile as _tf
import json as _js
from datetime import date as _dt
_etd = _tf.mkdtemp()
_t0 = _dt(2027, 1, 4)   # 月曜日
open(_etd + "/events.json", "w").write(_js.dumps({"events": [
    {"area": "atami", "date": "2027-01-09", "name": "花火大会"},
    {"area": "atami", "date": "2027-04-10", "name": "花火大会"},
    {"area": "atami", "date": "2027-02-01", "to": "2027-02-28", "name": "桜まつり"},
    {"area": "nowhere", "date": "2027-01-09", "name": "知らない温泉地"},
    {"area": "atami", "date": "2027-13-01", "name": "日付の誤り"},
    {"venue": "tokyo-dome", "date": "2027-01-09", "name": "ライブ"}]}, ensure_ascii=False))
_ecf = {"areas": {"atami": {"label": "熱海"}}, "search": {"days_ahead": 21, "scene_days_ahead": 150}, "holidays": ["2027-02-11"]}
_evl = _sc.load_area_events(_ecf, _etd)
_efd = _sc.event_fetch_days(_ecf, "atami", _t0)
check(len(_evl) == 3 and _evl[0]["slug"] == _evl[1]["slug"]
      and _dt(2027, 4, 10) in _sc.extra_dates(_ecf, _t0, "atami")
      and {_dt(2027, 1, 9), _dt(2027, 4, 10), _dt(2027, 2, 1), _dt(2027, 2, 6), _dt(2027, 2, 10)} <= _efd
      and _dt(2027, 2, 2) not in _efd and _dt(2027, 2, 3) not in _efd,
      "温泉地のイベント: 読み込み(知らない温泉地・日付の誤り・ライブ会場の行は除く)と、先の日付の取得(長い期間は初日と休みの前の夜だけ)")
import event_pages as _ep
_eg = _ep.groups(_ecf, _t0)
check([g["name"] for g in _eg] == ["花火大会", "桜まつり"] and _eg[0]["days"] == [_dt(2027, 1, 9), _dt(2027, 4, 10)]
      and _ep.day_label(_evl[2], _dt(2027, 2, 5)) == "桜まつりの期間中" and _ep.day_label(_evl[0], _dt(2027, 1, 9)) == "花火大会の日"
      and _ep.note_for(_evl[:1]).startswith("花火大会は、雨や風で"),
      "イベントのページ: 同じ温泉地・同じ名前の催しを1つにまとめる・見出しの言い方・花火は荒天の注意")

# 「温泉宿」で聞かれたときの答え(温泉のある宿の数)と、Bing の見張るURL
import build as _bd
_bd.DETAIL = {"1": {"bt": "温泉 大浴場 露天風呂"}, "2": {"bt": "大浴場"}, "3": {"bt": "天然温泉"}}
_ok = [(10000, {"no": "1", "name": "A館", "review": "4.5", "reviews": 100}), (8000, {"no": "2", "name": "Bホテル", "review": "4.9", "reviews": 100}),
       (12000, {"no": "3", "name": "C荘", "review": "4.7", "reviews": 100})]
_ot = _bd.onsen_txt(_ok, "日光", "大晦日")
check(_ot.startswith("このうち温泉(大浴場・露天風呂など)のある宿は2軒(最安¥10,000〜)") and "C荘" in _ot and "Bホテル" not in _ot
      and _bd.onsen_txt([_ok[1]], "日光", "大晦日").startswith("このうち、温泉") and _bd.onsen_txt([], "日光", "大晦日") == "",
      "温泉地の日付ページ: 空いている宿のうち、温泉のある宿の数・最安・口コミの高い温泉宿")
_bd.DETAIL = {}
import bing_submit as _bs
_B = "https://yadomikke.com"
_w = [_B + "/kusatsu/2027-01-09/", _B + "/dogo/", _B + "/zao/2026-12-01/"]
_rec = {"sent": {_B + "/dogo/": "2026-12-29"}, "watch": {_B + "/kusatsu/2027-01-09/": {"checked": "2026-12-29", "crawled": None}}}
check(_bs.pick_watch_checks(_w, _rec, "2026-12-30", _B) == [_B + "/dogo/"]
      and _bs.watch_sends(_w, _rec, "2026-12-30", _B, _w) == [_B + "/kusatsu/2027-01-09/"]
      and _bs.pick_urls(_w + [_B + "/x/"], {}, "2026-12-30", _B, 2, first=[_B + "/dogo/"])[0] == _B + "/dogo/",
      "Bing の見張るURL: 過ぎた日付は外す・3日以内に調べた/送ったものは後回し・まだ巡回されていないものを最優先で送る")

# Bing の巡回の確認: 間隔をあけ、「速すぎる」と断られたら待って1回だけやり直す
_calls, _slept = [], []
def _fake_call(m, k, body=None, query=None):
    _calls.append(query["url"])
    if len(_calls) == 1:
        raise RuntimeError("HTTP 400 ERROR!!! ThrottleHost")
    return {"d": {"HttpStatus": 200}}
_orig_call = _bs.call
_bs.call = _fake_call
_r = _bs.url_info("k", _B, _B + "/a/", sleep=_slept.append)
_bs.call = _orig_call
check(_r == {"HttpStatus": 200} and len(_calls) == 2 and _slept == [_bs.INFO_GAP, _bs.INFO_WAIT],
      "Bing の巡回の確認: 問い合わせの前に間隔をあけ、速すぎると断られたら待って1回だけやり直す")

print("\nすべて成功")
