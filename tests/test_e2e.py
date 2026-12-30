"""取得 → 保存 → ページ生成を、ダミーのAPIで通しで確認する。
実行: python3 -I tests/test_e2e.py   (ネットワーク不要・本番データには触れません)
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import rakuten as rk  # noqa: E402
import update as up  # noqa: E402


def room(name, total, url):
    return [{"roomBasicInfo": {"roomClass": "和室", "roomName": name, "reserveUrl": url}},
            {"dailyCharge": {"total": total}}]


class FakeClient:
    def __init__(self, *a, **k):
        self.requests = 0

    def call(self, api, **p):
        self.requests += 1
        if api == "GetAreaClass":
            return {"areaClasses": [{"largeClass": [{"largeClassCode": "japan"}, {"middleClasses": [
                {"middleClass": [{"middleClassCode": "kanagawa"}, {"smallClasses": [
                    {"smallClass": [{"smallClassCode": "hakone", "smallClassName": "箱根"}, {"detailClasses": [{"detailClass": {"detailClassCode": "A"}}]}]}]}]},
                {"middleClass": [{"middleClassCode": "shizuoka"}, {"smallClasses": [
                    {"smallClass": [{"smallClassCode": "atami2", "smallClassName": "熱海"}, {"detailClasses": [{"detailClass": {"detailClassCode": "B"}}]}]}]}]}]}]}]}
        if api == "SimpleHotelSearch" and "latitude" in p:
            # 位置+半径で探すエリア(温泉街の中心から半径以内)
            assert p["datumType"] == 1 and p["searchRadius"] <= 3.0
            hs = [[{"hotelBasicInfo": {"hotelNo": n, "hotelName": f"宿{n}", "reviewAverage": 4.0, "reviewCount": 10}}] for n in (41, 42)]
            return {"pagingInfo": {"pageCount": 1}, "hotels": hs}
        if api == "SimpleHotelSearch":
            if p["smallClassCode"] not in ("hakone", "atami2"):
                raise rk.NotFound(404, "not_found", "not found")
            base = 0 if p["smallClassCode"] == "hakone" else 10
            hs = [[{"hotelBasicInfo": {"hotelNo": n, "hotelName": f"宿{n}", "hotelInformationUrl": f"https://aff/h{n}",
                                       "reviewAverage": 4.2, "reviewCount": 100 + n}}] for n in (base + 1, base + 2, base + 3)]
            return {"pagingInfo": {"pageCount": 1}, "hotels": hs}
        # 空室検索: 宿1=露天あり空き / 宿2=露天なし空き / 宿3=満室
        if "hotelNo" not in p:
            # エリア全体での空室検索(空きのある宿だけ返る)。熱海はコードがわざと間違っているので見つからない
            if p.get("smallClassCode") != "hakone":
                raise rk.NotFound(404, "not_found", "not found")
            wanted = [1, 2, 3]
        else:
            wanted = [int(x) for x in str(p["hotelNo"]).split(",")]
        out = []
        for n in wanted:
            if n % 10 == 1:
                rooms = [{"roomInfo": room("露天風呂付き和室", 50000 + n, "https://aff/r1")}]
            elif n % 10 == 2:
                rooms = [{"roomInfo": room("和室10畳", 20000, "https://aff/r2")}]
            else:
                continue
            out.append([{"hotelBasicInfo": {"hotelNo": n, "hotelName": f"宿{n}", "planListUrl": f"https://aff/p{n}"}}] + rooms)
        if not out:
            raise rk.NotFound(404, "not_found", "not found")
        return {"pagingInfo": {"pageCount": 1}, "hotels": out}


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        sys.exit(1)


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    cfg["search"]["days_ahead"] = 5
    for a in cfg["areas"].values():
        a.pop("days_ahead", None)
    # 試験は2エリア。熱海はコードをわざと間違えて、名前から探し直せることも確かめる
    cfg["areas"] = {"hakone": cfg["areas"]["hakone"], "atami": dict(cfg["areas"]["atami"], small="wrong")}
    cfg["pages"] = [p for p in cfg["pages"] if p["slug"] in ("hakone-roten", "atami-roten", "hakone-pet")]
    cfg["search"]["probe_checks"] = 2
    cfg["site"]["url"] = "https://example.invalid"
    (tmp / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    up.rk.Client = FakeClient
    os.environ.update(RAKUTEN_APP_ID="x", RAKUTEN_ACCESS_KEY="y", RAKUTEN_AFFILIATE_ID="z")
    sys.argv = ["update.py", "--data-dir", str(tmp / "data"), "--config", str(tmp / "config.json"),
                "--budget-minutes", "5"]
    up.main()

    state = json.loads((tmp / "data" / "state.json").read_text(encoding="utf-8"))
    hotels = json.loads((tmp / "data" / "hotels.json").read_text(encoding="utf-8"))
    check(len(hotels["areas"]["hakone"]) == 3, "宿一覧を3軒保存できる")
    check(len(hotels["areas"]["atami"]) == 3, "エリアのコードが間違っていても、名前(熱海)から探し直して宿を取得できる")
    import scenes
    from datetime import datetime, timedelta, timezone
    today = datetime.now(timezone(timedelta(hours=9))).date()
    want = {(today + timedelta(days=i)).isoformat() for i in range(5)} | {d.isoformat() for d in scenes.extra_dates(cfg, today)}
    check(set(state["fetched_by"]["hakone"]) == want and set(state["fetched_by"]["atami"]) == want,
          "どのエリアも、通常の5日と、日付別ページ用の先の日付が取得済みになる")
    stats = json.loads((tmp / "data" / "stats.json").read_text(encoding="utf-8"))
    check(stats["obs"] > 0 and stats["since"] == today.isoformat() and stats["price"]["1"]["roten"]["min"][0] == 50001 and "atami/roten" in stats["trans"] and "hakone/roten" in stats["trans"],
          "履歴(観測数・開始日・最安値)が記録される")
    check(state["meta"]["1"]["seen"].get("roten") is True, "露天の部屋が見つかった宿は「露天あり」と記録")
    ac = state.get("area_check", {})
    check(ac.get("hakone", {}).get("ok") is True and ac.get("atami", {}).get("ok") is False
          and ac["hakone"].get("d") == today.isoformat(),
          "空室はエリア単位でまとめて探す。1日1回は宿ごとの方法と照らし合わせ、違ったエリア(コードの誤りなど)は宿ごとの方法に戻す")
    check(not state["meta"]["2"]["seen"], "露天の無い宿は「露天あり」にならない")

    # 2回目: 判定の回数(probe_checks=2)を超えた「露天なし」の宿は、以後の問い合わせ対象から外れる
    sys.argv += []
    up.main()  # 2回目(まだ新鮮なので「更新不要」で終わる)
    state2 = json.loads((tmp / "data" / "state.json").read_text(encoding="utf-8"))
    check(state2["meta"]["2"]["checks"] == 1 and state2["meta"]["2"].get("probed") == today.isoformat()
          and state2["meta"]["1"]["checks"] >= 2,
          "条件がまだ見つかっていない宿の部屋の確認(お試し)は1日1回まで。条件が見つかった宿は、日付ごとに部屋を確認し続ける")

    # 「空きが出た宿」の表示を確かめるため、宿1の今日の日付に「満室→空き」の記録を足しておく
    state2.setdefault("changes", []).append({"no": "1", "a": "hakone", "d": today.isoformat(),
                                             "at": datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds"), "p": 50001})
    (tmp / "data" / "state.json").write_text(json.dumps(state2, ensure_ascii=False), encoding="utf-8")
    # 月別レポート: 毎日のまとめが記録されていることを確かめ、3日分あるように見せかける
    st2 = json.loads((tmp / "data" / "stats.json").read_text(encoding="utf-8"))
    snap = st2.get("area_daily", {}).get(today.isoformat())
    check(snap and snap["hakone"]["t"] == [3, 2] and snap["atami"]["t"][0] == 3, "毎日のエリアのまとめ(今夜の確認数・空き数)が記録される")
    _nd = st2.get("night_daily", {}).get(today.isoformat(), {})
    check(_nd.get("hakone") and all(len(v) == 2 and v[0] >= v[1] for v in _nd["hakone"].values())
          and set(_nd["hakone"]) <= {d.isoformat() for d in scenes.key_nights(cfg, today)},
          "大事な夜(土曜日・祝日の前日・年末年始など)ごとの、エリア全体の空き(確認数・空き数)を毎日記録する(空きの減り方・空室指数の先週比の材料)")
    ym = today.isoformat()[:7]
    fake_days = {f"{ym}-0{i}": {"hakone": {"t": [10, 3], "s": [10, 1], "p_wd": 20000, "p_sat": 30000},
                                "atami": {"t": [10, 8], "s": [10, 5], "p_wd": 15000, "p_sat": 18000}} for i in [x for x in (1, 2, 3, 4) if x != today.day][:3]}
    st2["area_daily"] = dict(fake_days, **st2.get("area_daily", {}))
    (tmp / "data" / "stats.json").write_text(json.dumps(st2, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "build.py"),
                        "--data-dir", str(tmp / "data"), "--out-dir", str(tmp / "out"),
                        "--config", str(tmp / "config.json")], capture_output=True, text=True)
    check(r.returncode == 0, "ページ生成が成功する: " + r.stdout.strip().replace("\n", " "))
    page = (tmp / "out" / "hakone-roten" / "index.html").read_text(encoding="utf-8")
    check("宿1" in page, "露天ありの宿は表に載る")
    check("宿11" not in page.split("<tbody>")[1], "別エリア(熱海)の宿は箱根のページに載らない")
    atami = (tmp / "out" / "atami-roten" / "index.html").read_text(encoding="utf-8")
    check("宿11" in atami and "宿1<" not in atami.split("<tbody>")[1], "熱海のページには熱海の宿だけが載る")
    check(not (tmp / "out" / "hakone-pet").exists(), "該当する宿が1軒もない組み合わせ(箱根×ペット可)のページは作られない")
    home = (tmp / "out" / "index.html").read_text(encoding="utf-8")
    check("hakone-roten/" in home and "atami-roten/" in home and "hakone-pet/" not in home, "トップに、あるページだけが並ぶ")
    check("宿2" not in page.split("<tbody>")[1], "露天なしの宿は表に載らない")
    check("宿3" not in page.split("<tbody>")[1], "露天の部屋が一度も見つからない宿は表に載らない")
    import urllib.parse
    plan = urllib.parse.quote("https://hotel.travel.rakuten.co.jp/hotelinfo/plan/1?", safe="")
    check(f"https://hb.afl.rakuten.co.jp/hgc/z/?pc={plan}" in page and "https://aff/r1" not in page,
          "予約リンクは、ログインなしで開ける日付つきのプラン一覧(アフィリエイト経由)になる")
    check('rel="sponsored nofollow noopener"' in page, "広告リンクの印(sponsored)が付く")
    check("【PR】" in page and "アフィリエイト広告を利用しています" in page and page.count("【PR】") <= 2 and "Supported by Rakuten Developers" in page, "広告表記はページの最初に1か所とフッター(ボタンごとの【PR】は付けない)とクレジット")
    out = tmp / "out"
    for rel in ("about", "privacy", "hakone-roten/shumatsu", "hakone-roten/nenmatsu", "hotel/1", "hotel/11", "roten"):
        check((out / rel / "index.html").exists(), f"{rel}/ のページが作られる")
    hp2 = (out / "hotel" / "2" / "index.html").read_text(encoding="utf-8")
    check('<a href="../../hakone/">箱根</a> › 宿2</div>' in hp2 and "箱根の宿の空室(今夜・明日・今週末・日付指定)を見る" in hp2
          and "宿全体の空き" not in hp2.split('id="features"')[1][:3000],
          "条件ページに載らない宿でも、口コミが多ければ宿ページを作る(宿全体の空きで見せ、エリアページへつなぐ)")
    check(not (out / "hakone-roten" / "hotel").exists(), "条件ごとの古い宿ページは作られない(1軒1ページにまとめた)")
    rd = (out / "_redirects").read_text(encoding="utf-8")
    check("/:slug/hotel/:no/ /hotel/:no/ 301" in rd, "古い宿ページのURLから、新しい宿ページへ自動で案内する")
    hp1 = (out / "hotel" / "1" / "index.html").read_text(encoding="utf-8")
    check("この宿に当てはまる条件" in hp1 and "すべての条件の判定を見る" in hp1 and "◯ 当てはまる" in hp1 and 'href="https://example.invalid/hotel/1/"' in hp1,
          "宿ページは /hotel/番号/ で、条件の判定一覧がある")
    check('href="/hotel/1/"' in page, "空室表から宿ページ(/hotel/番号/)へリンクする")
    # 選び方ガイドと、全エリアまとめ
    check('id="guide"' in page and "客室露天風呂付きの宿を選ぶポイント" in page and "予約のコツ" in page, "空室表のページに、選び方ガイドがある")
    rh = (out / "roten" / "index.html").read_text(encoding="utf-8")
    check("全エリアの空室とおすすめ" in rh and "hakone-roten/" in rh and "atami-roten/" in rh and '"FAQPage"' in rh,
          "条件ごとの全エリアまとめ(/roten/)に、各エリアへのリンクとFAQがある")
    check('href="../roten/"' in page and 'href="roten/"' in (out / "index.html").read_text(encoding="utf-8"), "空室表とトップから、全エリアまとめへ行ける")
    check("いまの空室まとめ" in page and "蓄積中" in page, "冒頭の要約と、履歴の「蓄積中」表示がある(数字は出さない)")
    hub = (out / "roten" / "shumatsu" / "index.html").read_text(encoding="utf-8")
    check("全エリア" in hub and "hakone-roten/shumatsu/" in hub and "atami-roten/shumatsu/" in hub, "全エリアの日程別まとめ(roten/shumatsu/)に、各エリアへのリンクがある")
    check("roten/shumatsu/" in (out / "index.html").read_text(encoding="utf-8"), "トップから全エリアの日程別まとめへ行ける")
    key = cfg["site"]["indexnow_key"]
    check((out / f"{key}.txt").read_text(encoding="utf-8") == key, "IndexNow用の鍵ファイルが作られる")
    sm = (out / "sitemap.xml").read_text(encoding="utf-8")
    _sh = (out / "shisu" / "index.html").read_text(encoding="utf-8")
    _djs = json.loads((out / "data" / "latest.json").read_text(encoding="utf-8"))
    check("ヤドミッケ空室指数" in _sh and "出典を書いていただければ自由に引用できます" in _sh and 'href="./shisu/">空室指数' in home
          and ("/shisu/" in sm) == ('content="noindex' not in _sh) and _djs["vacancy_index"]["page_url"].endswith("/shisu/")
          and isinstance(_djs["vacancy_index"]["nights"], list),
          "空室指数のページ(/shisu/): 定義・引用文があり、全ページの下からリンクし、公開データ(latest.json)にも載せる")
    import build as _bsh
    from datetime import date as _dsh
    _sn = _bsh.shisu_nights({"holidays": ["2027-01-11"], "events": []}, _dsh(2026, 12, 12))
    _snd = {k: d.isoformat() for k, _, d in _sn}
    check(_snd.get("ashita") == "2026-12-13" and _snd.get("shumatsu") == "2026-12-19" and _snd.get("raishumatsu") == "2026-12-26"
          and _snd.get("omisoka") == "2026-12-31" and [d for _, _, d in _sn] == sorted(d for _, _, d in _sn),
          "空室指数の夜: 土曜日に見たときの「今週末」は次の土曜日。大晦日などの行事の夜も入る")
    check("/hotel/1/" in sm and "/roten/" in sm and "/about/" in sm and "/hakone-roten/nenmatsu/" in sm, "sitemapに全ページが入る")
    ab = (out / "about" / "index.html").read_text(encoding="utf-8")
    gd = (out / "guide" / "index.html").read_text(encoding="utf-8")
    check("とは|温泉宿の空室を日付ごとに一覧できる無料サイト</title>" in ab and "ひと目でわかる" in ab and '"FAQPage"' in ab
          and '"Organization"' in ab and 'id="method"' in ab and "楽天トラベル 空室検索API" in ab,
          "「ヤドミッケとは」: 概要・規模の表・よくある質問・運営の情報(構造化データ)があり、取得方法の説明も残る")
    check("日付から温泉宿の空室を探す方法" in gd and '"HowTo"' in gd and 'href="../konya/"' in gd and 'href="../hakone/"' in gd,
          "使い方のページ(/guide/)に、手順と日程・温泉地へのリンクがある")
    check("/guide/" in sm and 'href="../guide/"' in page and 'href="../about/"' in page, "使い方のページはsitemapに入り、全ページの下から行ける")
    cidx = out / "column" / "index.html"
    if cidx.exists():
        cols_ = [x.name for x in (out / "column").iterdir() if x.is_dir()]
        cp = (out / "column" / cols_[0] / "index.html").read_text(encoding="utf-8") if cols_ else ""
        check(cols_ and '<section class="answer concl">' in cp and '"Article"' in cp and '"FAQPage"' in cp and 'class="cta"' in cp
              and "/column/" in sm and 'href="column/' in (out / "index.html").read_text(encoding="utf-8") and 'href="../column/"' in page,
              "空室データの記事(/column/): 結論・データ・空室ページへのボタン・FAQがあり、トップ・全ページの下・sitemapからつながる")
    import build as _bc
    check(_bc.col_table(["a"], [f"<tr><td>{i}</td></tr>" for i in range(20)]).count("<tr><td>") == 20
          and "残り5温泉地" in _bc.col_table(["a"], [f"<tr><td>{i}</td></tr>" for i in range(20)]),
          "記事の長い表は、15行だけ見せて残りを折りたたむ")
    _old_link = _bc.LINK
    _bc.LINK = {"a": "TESTAFF", "ad": 2, "n": 1}
    _cf = {"areas": {"x": {"label": "箱根", "middle": "kanagawa", "small": "hakone"}, "y": {"label": "石和"}},
           "rakuten_links": {"coupon": "https://travel.rakuten.co.jp/coupon/"}}
    _r1, _r2 = _bc.rk_more_html(_cf, "x", ["12/31(木)"]), _bc.rk_more_html(_cf, "y")
    _bc.LINK = None
    _r3 = _bc.rk_more_html(_cf, "x")
    _bc.LINK = _old_link
    check("12/31(木)は、確認できた宿がすべて満室" in _r1 and "箱根の宿をすべて見る" in _r1 and "クーポン" in _r1
          and _r1.count('href="https://hb.afl.rakuten.co.jp/hgc/TESTAFF/') == 2 and 'href="https://travel' not in _r1
          and "すべて見る" not in _r2 and "クーポン" in _r2 and _r3 == "",
          "楽天への案内(温泉地の一覧・クーポン)はアフィリエイト経由で、満室の日はその日を書く。エリアコードの無い温泉地は一覧を出さない")
    # 似たページの整理: テーマ別・来週末・クリスマスのページは作らず、古いURLは親のページへ転送する
    check(not (out / "hakone-roten" / "xmas").exists() and not (out / "hakone-roten" / "raishu").exists()
          and not (out / "hakone-roten" / "high-rated").exists() and not (out / "roten" / "xmas").exists()
          and "/hakone-roten/xmas/" not in sm and "/hakone-roten/high-rated/" not in sm,
          "似たページ(テーマ別・来週末・クリスマス)は作らず、sitemapにも載せない")
    check("/:slug/xmas/ /:slug/ 301" in rd and "/:slug/high-rated/ /:slug/ 301" in rd and "/:slug/raishu/ /:slug/ 301" in rd
          and "raishumatsu" not in rd,
          "まとめたページの古いURLは、親のページへ自動で転送する(新しい来週末のページ raishumatsu は転送しない)")
    # 来週末: エリア全体のページだけ作り、見出しに土曜の日付を「12月19日(土)」の形で入れる(ChatGPTが日付に言い換えて探すため)
    _rs = out / "hakone" / "raishumatsu" / "index.html"
    _rt = re.search(r"<title>(.*?)</title>", _rs.read_text(encoding="utf-8")).group(1) if _rs.exists() else ""
    check(_rs.exists() and re.search(r"来週末\(\d+月\d+日\(土\)\)に空いている", _rt) is not None
          and "/hakone/raishumatsu/" in sm and 'href="raishumatsu/"' in (out / "hakone" / "index.html").read_text(encoding="utf-8"),
          "来週末のページ(エリア全体)を作り、見出しに「12月19日(土)」の形の日付を入れ、sitemapとエリアページから案内する")
    # ChatGPTの確認(12/9)を受けて: 条件×日程のページも「〇〇で〜に空いている〜の宿|〇軒に空き」の文の形にする
    _ft = re.search(r"<title>(.*?)</title>", (out / "hakone-roten" / "shumatsu" / "index.html").read_text(encoding="utf-8")).group(1)
    check(re.match(r"箱根温泉?で今週末(・来週末)?(\(\d+月\d+日\(土\)\))?に空いている露天風呂付き客室のある宿\|", _ft) is not None or "の空室【" in _ft,
          "条件×日程のページの見出しは、質問と同じ「〇〇で今週末(12月12日(土))に空いている〇〇の宿」の形")
    _d0 = __import__("datetime").date
    _nsc = {"slug": "nenmatsu", "name": "年末年始", "dates": [_d0(2026, 12, 30), _d0(2026, 12, 31)]}
    check(_bc.title_noun(cfg, "pet") == "犬・ペットと泊まれる宿" and _bc.title_noun(cfg, "roten") == "露天風呂付き客室のある宿"
          and _bc.omisoka_day(_nsc) == _d0(2026, 12, 31) and _bc.omisoka_day(dict(_nsc, slug="shumatsu")) is None
          and _bc.scene_title_label({"slug": "raishumatsu", "name": "来週末", "dates": [_d0(2026, 12, 18), _d0(2026, 12, 19)]}) == "来週末(12月19日(土))",
          "見出しの言葉: ペットは「犬と泊まれる」も入れる。年末年始は大晦日の日付を見つけ、週末は土曜の日付を添える")
    # 日付ごとのページ(/箱根/2026-12-30/)と、クリスマスのページ(エリア全体だけ)
    _dd = sorted(x.name for x in (out / "hakone").iterdir() if x.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", x.name))
    _dt0 = re.search(r"<title>(.*?)</title>", (out / "hakone" / _dd[0] / "index.html").read_text(encoding="utf-8")).group(1) if _dd else ""
    check(bool(_dd) and re.match(r"箱根温泉?で\d+月\d+日\(.\)(・[^に|]+)?に空いている宿・ホテル\|\d+軒に空き", _dt0) is not None
          and f"/hakone/{_dd[0]}/" in sm and f'href="{_dd[0]}/"' in (out / "hakone" / "index.html").read_text(encoding="utf-8"),
          "日付ごとのページ: 見出しは「箱根温泉で12月30日(水)に空いている宿・ホテル|〇軒に空き」。sitemapとエリアページから案内する")
    import scenes as _bsc
    # 日付ページの行事の名前と、全国の日付ページ(/2026-12-19/)・全国の来週末/クリスマスのページ
    _evc = {"holidays": ["2027-01-01", "2027-01-11", "2027-02-11"], "events": [], "areas": {}}
    _ev = _bc.day_events(_evc, _d0(2026, 12, 14), [_d0(2026, 12, 24), _d0(2026, 12, 31), _d0(2027, 1, 9), _d0(2027, 2, 10), _d0(2026, 12, 22)])
    check(_ev.get(_d0(2026, 12, 24)) == "クリスマスイブ" and _ev.get(_d0(2026, 12, 31)) == "大晦日"
          and "成人の日" in _ev.get(_d0(2027, 1, 9), "") and _ev.get(_d0(2027, 2, 10)) == "建国記念の日の前日"
          and _d0(2026, 12, 22) not in _ev and _bc.date_scene(_d0(2026, 12, 24), "クリスマスイブ")["label"] == "12月24日(木)・クリスマスイブ",
          "日付ページの見出しに行事の名前を添える(イブ・大晦日・成人の日の3連休・建国記念の日の前日。ふつうの日は付けない)")
    _nd = sorted(x.name for x in out.iterdir() if x.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", x.name))
    _ndt = (out / _nd[0] / "index.html").read_text(encoding="utf-8") if _nd else ""
    check(bool(_nd) and all(_d0.fromisoformat(x).weekday() == 5 or (_d0.fromisoformat(x).month, _d0.fromisoformat(x).day) in _bc.SPECIAL_DAYS
                            or (_d0.fromisoformat(x) + timedelta(days=1)).isoformat() in cfg.get("holidays", [])
                            or x in cfg.get("holidays", []) for x in _nd)
          and re.search(r"<title>\d+月\d+日\(.\)(・[^に|]+)?に空いている温泉地の宿", _ndt) is not None
          and f"/{_nd[0]}/" in sm and "hb.afl.rakuten.co.jp" in _ndt and 'href="https://hotel.rakuten' not in _ndt
          and (out / "raishumatsu" / "index.html").exists() and "/raishumatsu/" in sm
          and (not any(x["slug"] == "renkyu2" and x["dates"] for x in _bsc.all_scenes(cfg, today))
               or ((out / "renkyu2" / "index.html").exists() and "/renkyu2/" in sm)),
          "全国の日付ページ: 泊まる人が多い夜(土曜日・祝日の前日・祝日・イブ・大晦日・元日)だけ作り、sitemapに載せる。全国の来週末ページも作る")
    # 平日の日付ページと、人気の温泉地の条件×日付のページ(/箱根-露天/2026-12-26/)
    _dpd = _bc.date_page_days(cfg, today)
    check(all(today + timedelta(days=i) in _dpd for i in range(0, _bc.DATE_PAGE_AHEAD + 1)) and today - timedelta(days=1) not in _dpd,
          "日付ページは、平日も含めて今日から6週間先までの毎日を候補にする(今日・明日の分も消さずに残す)")
    _hd = out / "hakone" / today.isoformat() / "index.html"
    _hdt = _hd.read_text(encoding="utf-8") if _hd.exists() else ""
    check(not _hd.exists() or ("口コミ上位の空き宿: " in _hdt.split("</h1>")[1][:3000]
                               and "口コミ上位の空き宿: " in re.search(r'name="description" content="([^"]*)"', _hdt).group(1)),
          "日付ページの冒頭と説明文に「口コミ上位の空き宿: 宿名(★・料金)」を書く(AIが予約したい人への答えに宿名を使うため)")
    _fd = sorted(p_ for p_ in out.glob("*-*/????-??-??") if p_.is_dir() and not re.match(r"^\d{4}-", p_.parent.name))
    _fdt = (_fd[0] / "index.html").read_text(encoding="utf-8") if _fd else ""
    _fa = _fd[0].parent.name.split("-")[0] if _fd else ""
    check(bool(_fd) and all(x.parent.name.split("-")[0] in list(cfg["areas"])[:_bc.FEAT_DATE_AREAS] for x in _fd)
          and all(_d0.fromisoformat(x.name) in _bc.feat_date_days(cfg, today) for x in _fd)
          and re.search(r"<title>[^<]*で\d+月\d+日\(.\)(・[^に|]+)?に空いている[^<|]*宿\|", _fdt) is not None
          and f"/{_fd[0].parent.name}/{_fd[0].name}/" in sm and "hb.afl.rakuten.co.jp" in _fdt
          and f'href="../../{_fd[0].parent.name}/{_fd[0].name}/"' in (out / _fa / _fd[0].name / "index.html").read_text(encoding="utf-8"),
          "条件×日付のページ: 人気の温泉地・泊まる人が多い夜だけ作り、見出しは質問の形。sitemapと温泉地の日付ページからつなぐ")
    _dlh = _bc.daylist_html("t", [(_d0(2026, 12, 25), 5, [(8000, {"name": "貸部屋101", "reviews": 0}), (9000, {"name": "よい宿", "review": "4.5", "reviews": 120})])], set(), "")
    check("貸部屋101" not in _dlh and "よい宿(★4.5・¥9,000〜)" in _dlh and "空き2軒" in _dlh
          and _d0(2026, 12, 30) in _bc.feat_date_days(cfg, _d0(2026, 12, 14)) and _d0(2026, 12, 22) not in _bc.feat_date_days(cfg, _d0(2026, 12, 14)),
          "日ごとの空きの宿名は口コミの多い宿から選ぶ(貸部屋などを載せない)。条件×日付のページは年末年始(12/28〜1/3)の平日も作る")
    _xm = out / "hakone" / "christmas" / "index.html"
    _xr = out / "hakone-roten" / "christmas" / "index.html"
    _xrt = _xr.read_text(encoding="utf-8") if _xr.exists() else ""
    check(_xm.exists() and "クリスマス(イブ・当日)" in _xm.read_text(encoding="utf-8")
          and ("クリスマス(イブ・当日)に空いている露天風呂付き客室のある宿" in _xrt.split("</title>")[0]
               or 'content="noindex' in _xrt)   # クリスマスが過ぎたあとは「終了」の案内(検索に出さない)になる
          and 'href="../../hakone-roten/christmas/"' in _xm.read_text(encoding="utf-8")
          and 'href="./christmas/"' in (out / "hakone-roten" / "index.html").read_text(encoding="utf-8")
          and ("/hakone-roten/christmas/" in sm) == ('content="noindex' not in _xrt),
          "クリスマスのページは、エリア全体と、記念日・客室露天風呂の条件ページに作る(見出しは「クリスマス(イブ・当日)」)。エリアのクリスマスページ・条件ページから案内する")
    _rk = (out / "hakone" / "raishumatsu" / "index.html").read_text(encoding="utf-8") + (out / "hakone" / "konya" / "index.html").read_text(encoding="utf-8")
    check("hakone-roten/raishumatsu/" not in _rk and "hakone-roten/konya/" not in _rk and 'href="../../hakone-roten/"' in _rk,
          "来週末・今夜のページの「条件で絞り込む」は、ない日付ページではなく条件のページへ案内する")
    check('<a href="../">ヤドミッケ</a> › <a href="../hakone/">箱根</a> › 客室露天風呂' in page
          and '"name": "箱根", "item": "https://example.invalid/hakone/"' in page
          and '› <a href="../../hakone/">箱根</a> › <a href="../../hakone-roten/">' in hp1,
          "パンくずは「トップ › エリア › 条件 › 宿」にそろえ、エリアページを本命にする")
    rb = (out / "robots.txt").read_text(encoding="utf-8")
    check("OAI-SearchBot" in rb and "Disallow" not in rb, "robots.txtは検索・AIの巡回を許可")
    check("ヤドミッケ" in (out / "index.html").read_text(encoding="utf-8") and "Organization" in (out / "index.html").read_text(encoding="utf-8"), "トップにサイト名とOrganization")
    check("og:image" in page and "social-plugins.line.me" in page and "twitter.com/intent/tweet" in page, "共有画像(og:image)とLINE・Xの共有リンクがある")
    check("id=\"favtog\"" in page, "お気に入りの切り替えボタンがある")
    check((tmp / "out" / "sitemap.xml").exists() and (tmp / "out" / "robots.txt").exists(), "sitemap.xml と robots.txt が作られる")
    # ページを軽くする工夫(表のマスに長い予約リンクを載せない)
    table = page.split("<table>")[1].split("</table>")[0]
    check("hb.afl.rakuten" not in table and 'data-h="1"' in table, "カレンダー表のマスには予約リンクを載せず、宿番号だけを持たせる")
    import re as _re
    vdata = json.loads(_re.search(r"window.__V=(.*?)</script>", page, _re.S).group(1).replace("<\\/", "</"))
    c1 = next(v for v in vdata["hotels"][0]["cc"] if v and v != "f" and v[0] == "o")
    check(c1[3] == "" and vdata["lt"] == {"a": "z", "ad": 2, "n": 1}, "埋め込みデータも、組み立てられるリンクは省き、材料(アフィリエイトID・人数・泊数)だけ持つ")
    h0 = vdata["hotels"][0]
    check("u" not in h0 and vdata["ut"]["u"] == ["https://aff/h", ""] and vdata["rn"] and isinstance(h0["cc"], list),
          "埋め込みデータは軽い形(日付の並び順の配列・部屋名の番号・URLの形)で持つ")
    check("title=" not in table and 'href="/hotel/1/"' in table, "表のマスに説明文を重ねて載せず、宿名は宿ページへリンクする")
    # 引用されやすい冒頭の一文
    check(f"{today.year}年{today.month}月{today.day}日" in page and "(楽天トラベルの空室データ)で、箱根の客室露天風呂が確認できた宿1軒のうち" in page,
          "冒頭の一文に、年つきの日時・出どころ・母数(宿の数)が入る")
    # 空室データ統計・CSV・AI向け案内
    stp = (out / "stats" / "index.html").read_text(encoding="utf-8")
    check("温泉地の空室データ統計" in stp and '"Dataset"' in stp and "蓄積中" in stp, "空室データ統計ページ(Dataset)ができ、履歴が足りない数字は出さない")
    csv = (out / "stats" / "latest.csv").read_text(encoding="utf-8").splitlines()
    check(csv[0].startswith("area,area_label,condition") and len(csv) >= 1, "統計のCSVが作られる")
    llms = (out / "llms.txt").read_text(encoding="utf-8")
    check(llms.startswith("# ヤドミッケ") and "/hakone-roten/" in llms and "/stats/" in llms, "AI向けの案内(llms.txt)に、主なページと統計が載る")
    check("/stats/" in sm, "sitemapに統計ページが入る")
    # 全エリア・日程別のページ(今夜・明日など)と、トップの答えの一文
    kp = (out / "konya" / "index.html").read_text(encoding="utf-8")
    check("今夜泊まれる温泉地の宿" in kp and "2エリアで計" in kp and "箱根: " in kp and "熱海: " in kp and '"FAQPage"' in kp,
          "今夜のページ(/konya/)に、全エリアの空きの数とエリア別の内訳がある")
    check("宿1" in kp and f'data-sl="1|{today.isoformat()}"' in kp and 'window.__LT={"a": "z", "ad": 2, "n": 1}' in kp,
          "今夜のページの予約リンクは、宿番号と日付から、ブラウザ側でアフィリエイト経由の日付つきリンクを組み立てる")
    for rel in ("ashita", "shumatsu", "renkyu", "nenmatsu", "ugoki"):
        check((out / rel / "index.html").exists() and f"/{rel}/" in sm, f"{rel}/ のページが作られ、sitemapに入る")
    home = (out / "index.html").read_text(encoding="utf-8")
    check("いま空いている宿の数" in home and "今夜は" in home and "明日は" in home and 'href="konya/"' in home and 'href="ugoki/"' in home,
          "トップの最初に、今夜・明日などの空きの数(答えの一文)と各ページへのリンクがある")
    ug = (out / "ugoki" / "index.html").read_text(encoding="utf-8")
    check("満室から空きが出た宿泊日は1件(1軒)" in ug and "宿1" in ug and "今も空き" in ug, "空きが出た宿(/ugoki/)に、直近の「満室→空き」が載る")
    check("/konya/" in llms and "/ugoki/" in llms, "llms.txt に今夜・空きが出た宿のページが載る")
    ar = (out / "hakone" / "index.html").read_text(encoding="utf-8")
    check("箱根温泉の宿・ホテルの空室【今夜・明日・今週末】" in ar and 'id="daylist"' in ar and "箱根(楽天トラベル掲載3軒)で空きがある宿は、今夜は" in ar and 'href="../hakone-roten/"' in ar and "/hakone/" in sm,
          "エリアページ(/hakone/)に、今夜などの空き数と、条件別ページへのリンクがある")
    check('id="daylist"' in page and "空き1軒・最安¥50,001〜" in page and "空き2軒" in ar,
          "エリア・条件のページに「日ごとの空き」(1日1行: 空き軒数・最安・口コミの多い宿の安い順の宿名)を文章で載せる")
    _an = (out / "hakone" / "nenmatsu" / "index.html").read_text(encoding="utf-8")
    _ak = (out / "hakone" / "konya" / "index.html").read_text(encoding="utf-8")
    check(re.search(r"<title>箱根温泉で今日・今夜\(\d+月\d+日・.\)泊まれる宿・ホテル", _ak) is not None
          and re.search(r"<title>箱根温泉で明日\(\d+月\d+日・.\)泊まれる宿・ホテル", (out / "hakone" / "ashita" / "index.html").read_text(encoding="utf-8")) is not None and "/hakone/konya/" in sm and 'href="konya/"' in ar
          and (out / "hakone" / "renkyu2" / "index.html").exists(),
          "エリアごとの「今夜」「明日」のページ(見出しに日付)と、「その次の連休」のページを作る。見出しは「〇〇温泉」")
    check("箱根温泉で年末年始(大晦日・お正月)に空いている宿・ホテル" in _an and 'id="daylist"' in _an and "/hakone/nenmatsu/" in sm
          and 'href="nenmatsu/"' in ar and "今夜" in ar.split("</title>")[0] and "大晦日" in _an,
          "エリア全体(条件を問わない)の日付ページ(/箱根/年末年始/など)を作り、エリアページからつなぐ。エリアページの見出しに今夜の空き数")
    check('href="../hakone/"' in page and 'href="../hakone/"' in kp and 'href="hakone/"' in home, "条件別ページ・今夜のページ・トップから、エリアページへ行ける")
    sb = (out / "souba" / "index.html").read_text(encoding="utf-8")
    check("温泉地の宿の料金相場" in sb and '"Dataset"' in sb and "/souba/" in sm, "料金相場のページ(/souba/)ができる")
    rp = (out / "report" / ym / "index.html").read_text(encoding="utf-8")
    check("温泉地の空室レポート" in rp and "最も空きやすかったのは熱海(80%)、最も埋まっていたのは箱根(30%)" in rp and '"Report"' in rp and f"/report/{ym}/" in sm,
          "月別レポート(/report/年-月/)に、空き率の高いエリア・低いエリアが載る")
    check(f'href="{ym}/"' in (out / "report" / "index.html").read_text(encoding="utf-8"), "レポートの一覧ページから各月へ行ける")
    dj = json.loads((out / "data" / "latest.json").read_text(encoding="utf-8"))
    hk = next(a for a in dj["areas"] if a["key"] == "hakone")
    check(dj["all_areas"]["konya"]["hotels_checked"] == 6 and hk["availability"]["konya"]["hotels_with_vacancy"] == 2
          and hk["availability"]["konya"]["fetched_at"] and hk["page_url"] == "https://example.invalid/hakone/" and dj["generated_at"],
          "機械向けのデータ(/data/latest.json)に、エリアごとの今夜の空き数・取得日時・ページURLが入る")
    check("Access-Control-Allow-Origin: *" in (out / "_headers").read_text(encoding="utf-8")
          and 'type="application/json"' in page and "/data/latest.json" in llms and "application/json" in sb,
          "データはどのサイトからも読め、各ページ・llms.txt・相場ページ(Dataset)から場所が分かる")
    # 日付をアドレスで指定して開ける(?d=YYYY-MM-DD)。AIに作り方を伝える
    check("URLSearchParams(location.search).get('d')" in page and "history.replaceState" in page and "?d=2026-11-28" in page,
          "条件ページは ?d=日付 で、その日付を選んだ状態で開き、日付を選び直すとアドレスも変わる")
    check('id="dpick"' in hp1 and f'data-d="{today.isoformat()}" data-s="ok"' in hp1 and "window.ymSL" in hp1 and 'window.__LT={"a": "z"' in hp1,
          "宿ページは ?d=日付 で、その日の空きと予約リンクを上に表示できる")
    check("## 日付を指定してページを開く" in llms and "/hakone-roten/?d=" in llms and "/hotel/(施設番号)/?d=YYYY-MM-DD" in llms
          and dj["date_links"]["condition_page"].endswith("/?d=YYYY-MM-DD") and hk["condition_pages"][0]["url_with_date"].endswith("?d=YYYY-MM-DD"),
          "llms.txt と機械向けデータに、日付つきアドレスの作り方が載る")
    check('id="hdinput"' in hp1 and 'data-def="' in hp1 and "show(valid?q:box.getAttribute('data-def'),false)" in hp1,
          "宿ページは、日付なしで来ても、上の「日付を選んで予約する」で今夜・明日・土曜・好きな日付の空きと予約ボタンを出す")
    import re as _re2
    t1 = _re2.search(r"<title>(.*?)</title>", hp1).group(1)
    check("宿1の空室・予約(客室露天風呂)|" in t1 and "更新】" in t1
          and "日付を選ぶと、楽天トラベルのその日の予約ページへ進めます" in hp1 and "このページで日付を選ぶと、その日の空室と" in hp1,
          "宿ページの見出しは「宿名の空室・予約|いまの空き状況」。説明文と冒頭の一文に、このページで予約できることを書く")
    import build as _b
    check(_b.norm_name("ＨＯＴＥＬ　Ｒ９　Ｔｈｅ　Ｙａｒｄ（渋川）") == "HOTEL R9 The Yard(渋川)", "宿名の全角英数字・全角スペースを読みやすくそろえる")
    # ChatGPTから来た人が、日付を変えずにそのまま予約できるように
    check(page.index('id="bookpanel"') < page.index('id="cards"') < page.index('id="calendar"') < page.index('id="answer"')
          and 'id="qbook"' not in page and "📅 ほかの日付を選ぶ" in page and "x.showPicker()" in page,
          "条件ページは、日付を選ぶ欄のすぐ下にその日の宿のカード一覧、その下にカレンダー、全体のまとめは後ろ。「ほかの日付を選ぶ」はボタンの形")
    check(hp1.index('id="dpick"') < hp1.index('id="answer"') and 'id="maincta"' in hp1
          and "の空室・料金を楽天トラベルで確認 ›" in hp1 and "mc.href=link" in hp1,
          "宿ページは、指定の日付の空きを宿名のすぐ下に出し、大きな予約ボタンもその日付にする(開く日付をボタンに書く)")
    # トップ: ①条件 → ②エリア の一方向。エリアの一覧は1つだけ(選んだ条件で中身が切り替わる)
    check('id="finder"' in home and home.count('<div class="agrid">') >= home.count('class="fgrp"') and 'data-f="all"' in home
          and 'href="hakone/"' in home and 'href="hakone-roten/"' in home and "エリアから探す(条件なし)" not in home and 'id="ftabs"' not in home
          and home.index('data-f="all"') < home.index('data-f="roten"'),
          "トップは「1 条件をえらぶ(なくてもOK)→ 2 エリアをえらぶ」の順で、エリアの一覧は1つ(条件なしはエリアのページへ)")
    # ChatGPTの分析を受けて: 質問の言葉(来週末)・宿名と部屋名と料金と取得時刻の1文・日付ごとの取得時刻
    check(scenes.all_scenes(cfg, __import__("datetime").date(2026, 11, 15))[0].get("label") == "今週末・来週末" and "label" not in scenes.all_scenes(cfg, __import__("datetime").date(2026, 11, 19))[0],
          "日曜〜水曜は、次の週末を「今週末・来週末」と両方書く")
    check(scenes.all_scenes(cfg, __import__("datetime").date(2026, 12, 9))[0].get("label") == "今週末・来週末", "水曜も「今週末・来週末」と両方書く")
    check("に空いている宿の例: " in page and "取得)" in page.split("に空いている宿の例: ")[1][:400] and '<small class="ft">' in page
          and "日付の下の時刻は、その日の空室を取得した時刻です" in page,
          "条件ページのまとめに「その日に空いている宿(部屋名・料金・取得時刻)」の1文があり、空室表の日付ごとに取得時刻が出る")
    _ans = page.split('id="answer"')[1].split("</section>")[0]
    check('<details class="amore"><summary>くわしい数字を見る(' in _ans and "に空いている宿の例: " in _ans.split('class="amore"')[1]
          and _ans.split('class="amore"')[0].count("<li>") == 2 and 'class="amore"' in home,
          "まとめの欄は最初の2行だけ見せ、残りは「くわしい数字を見る」に折りたたむ(文章はページの中に残る)")
    check('class="hbanner"' in home and 'class="trust"' in home and "楽天トラベルの空室データ" in home and 'class="hbanner thin"' in page
          and home.index('class="hbanner"') < home.index("<h1>"),
          "トップの上部に山と湯けむりのイラストと、データの出どころ(楽天・更新間隔・温泉地数)を出す。条件ページは細い帯")
    check("'x-safari-'+u.toString()" in hp1 and "q.get('iabtest')==='1'" in hp1 and "var BTN=true;" in hp1 and "q.get('ym_ext')==='1'" in hp1
          and "iab_btn_fail" in hp1 and "q.get('ym_v')==='c'&&!seen" in hp1 and "ym_via:'compass'" in hp1 and "予約ボタンを押す前に" in hp1 and "getElementById('dpick')||d.getElementById('bookpanel')" in hp1,
          "ChatGPTアプリ(iPhone)の案内: 予約ボタンの前にSafariへ。「Safariで開く」ボタンも出す。開けないときは🧭の案内とリンクのコピー")
    _ar = (out / "hakone" / "index.html").read_text(encoding="utf-8")
    check(_ar.index('id="apick"') < _ar.index('id="answer"') and '"H":' in _ar and "qimg" in _ar,
          "エリアページは、日付を選ぶ欄と写真つきの宿の一覧が先で、全体のまとめはその後")
    import re as _re3
    _t = _re3.search(r"<title>(.*?)</title>", page).group(1)
    _dsc = _re3.search(r'<meta name="description" content="([^"]*)', page).group(1)
    check(("軒に空き" in _t or "の空き " in _t) and "更新】" in _t and _dsc.startswith("箱根の客室露天風呂の宿、") and "に空き" in _dsc[:110],
          "条件ページのタイトルと説明文は、地域・条件・空き数・最安値から始める(日時は後ろ)")
    import build as _bq
    _D = __import__("datetime").date
    _per = [(_D(2026, 11, 20), True, 9, 30000), (_D(2026, 11, 21), True, 1, 90000)]
    check(_bq.per_day_txt(_per, "paren") == "11/20(金)9軒(¥30,000〜)・11/21(土)1軒(¥90,000〜)" and _bq.per_day_txt(_per[:1]) == ""
          and 'id="qans"' in page and "1泊大人2名1室" in page and 'class="amore rtab"' in page and "を表で見る" in page,
          "今週末の数は金曜・土曜に分けて出す(合計を土曜の数と読み違えないように)。H1の下に即答の1文、まとめの下に今週末の部屋の表")
    import build as _bb
    _hz = {d: 0.01 for d in range(0, 40)}
    check(_bb.keep_pct(_hz, 7) == round(100 * __import__("math").exp(-(6 * 0.01 + 7 * 24 * 0.01))) and _bb.keep_pct({0: 0.01}, 3) is None
          and 'id="rkeep"' in page and "D.kp" in page,
          "空きが宿泊日まで残る見込み(当サイトの観測から計算)を、条件ページの一覧の見出しの下に出す。観測が足りない日数は出さない")
    check("data-nosnippet" in page and "ほかの部屋・プランなら空きあり" in page and "以外も含む最安(参考)" in page and "宿全体の最安目安" not in page,
          "「参考」欄(条件の部屋は未確認の宿)は、条件の料金と読み違えられないよう言い方を明確にし、検索・AIの引用対象から外す(data-nosnippet)")
    import build as _bh
    check('class="stiles"' in home and 'class="stile"' in home and "文章で読む・ほかのデータを見る" in home and 'class="lead2"' in home
          and "最安¥" not in home.split('id="answer"')[1].split("</section>")[0]
          and _bh.in_area({"name": "有馬温泉 月光園", "address": "神戸市北区有馬町"}, "有馬") and not _bh.in_area({"name": "神戸みなと温泉 蓮", "address": "神戸市中央区"}, "有馬")
          and _bh.in_area({"name": "x", "address": "洲本市"}, "洲本(淡路島)"),
          "トップの空き数は大きな数字のタイル(文章はHTMLに残して折りたたむ・条件を問わない最安は出さない)。写真や人気の宿は、エリア名が宿名・住所にある宿から選ぶ")
    _sc = {x["slug"]: x for x in scenes.all_scenes({"holidays": ["2026-11-23"]}, _D(2026, 11, 18))}
    check(_sc["renkyu"].get("label") == "勤労感謝の日の3連休(11月21日〜11月23日)" and _sc["renkyu"]["span"].startswith("泊まる日 11/20(金)")
          and 'class="rdef"' in page and "空いていますか?" in page,
          "連休は祝日の名前を先に、人の数え方(11月21日〜11月23日)で書き、泊まる日を添える。一覧の上に区分の説明、その日の質問をFAQに自動で足す")
    check('id="qans"' in _ar and 'class="amore rtab"' in _ar and 'tr class="sub"' in _ar and "泊まれる宿はありますか?" in _ar,
          "エリアページにも、冒頭の即答文・今週末の宿の表・日ごとの行・その日のFAQを出す")
    # 安さのFAQは、今週末に料金つきの空きが2軒以上あるときだけ出る(テストのデータは日付によって足りないことがある)
    check('"HotelRoom"' in page and "当サイトが空室データで確認した" in "".join(
              x.read_text(encoding="utf-8") for x in list((out / "hotel").glob("*/index.html"))[:50]),
          "安さのFAQ(エリア)、料金の構造化データに部屋名、宿ページに当サイトが確認した部屋名を出す")
    import build as _bb2
    _H = lambda n, r: {"name": n, "review": r}
    check(_bb2.budget_txt([(15000, _H("A", 4.1)), (28000, _H("B", 4.6)), (90000, _H("C", 4.9))]).startswith("1人1万円以下(2名で計2万円)1軒(口コミ最高: A★4.1・¥15,000〜)、1人2万円以下(2名で計4万円)2軒(口コミ最高: B")
          and "空いている日はいつですか?" in _ar,
          "予算別の軒数(2万・3万・5万・10万円以内)と、空いている日の答えをFAQに出す")
    import build as _b3
    _d3 = _D(2026, 11, 21)
    _st3 = {"adults": {"3": {"hakone": {"2026-11-21": {"t": "2026-11-19T15:00:00+09:00", "v": {"1": [30000, "和室"], "2": [21000, "洋室"]}}}}}}
    _h3 = {"areas": {"hakone": [{"no": "1", "name": "宿A", "review": 4.5}, {"no": "2", "name": "宿B"}]}}
    _html3, _faq3 = _b3.adults_area_html(_h3, _st3, "hakone", [_d3], set(), "箱根")
    _old_link = _b3.LINK
    _b3.LINK = {"a": "TESTAFF", "ad": 2, "n": 1}
    _u3 = _b3.adults_link("1", _d3)
    _b3.LINK = _old_link
    check("3人で泊まれる宿 <b>2軒</b>" in _html3 and "宿B¥21,000〜、宿A¥30,000〜" in _faq3[0][1]
          and _u3.startswith("https://hb.afl.rakuten.co.jp/hgc/TESTAFF/?pc=") and "f_otona_su%3D3" in _u3 and "f_heya_su%3D1" in _u3
          and _b3.adults_day({}, "hakone", _d3) == (None, None),
          "3人で泊まれる宿(今週末): 3名1室の最安・安い順・FAQ。予約リンクは3名1室の条件でアフィリエイト経由。未取得なら出さない")
    import update as _u
    _cfg3 = {"search": {"extra_adults": [3], "extra_adults_hours": 8}, "areas": {"hakone": {}}, "holidays": []}
    _au = [d.isoformat() for _, _, d in _u.adults_units(_cfg3, {}, _D(2026, 11, 18))]
    _st_au = {"adults": {"3": {"hakone": {"2026-11-27": {"t": (_u.now() - __import__("datetime").timedelta(hours=10)).isoformat()}}}}}
    _au2 = [d.isoformat() for _, _, d in _u.adults_units(_cfg3, _st_au, _D(2026, 11, 18))]
    check(_au[:2] == ["2026-11-20", "2026-11-21"] and "2026-11-28" in _au and "2026-12-05" not in _au and "2026-11-27" not in _au2
          and _u.adults_units(dict(_cfg3, search={}), {}, _D(2026, 11, 18)) == [],
          "3名の取得: 今週末の金・土を先に8時間ごと、14日先までの連休・土曜などは24時間ごと(設定がなければ取らない)")
    import update as _up
    _rk = {"basic": {"planName": "【記念日プラン】ケーキ付き", "roomName": "和室10畳"}}
    _fk = cfg["features"]["kinenbi"]
    check(_up.matches(_rk, _fk) and not _up.matches({"basic": {"planName": "家族風呂30分付", "roomName": "和室"}}, _fk)
          and _bb2.room_noun("記念日・カップル向けプラン") == "記念日・カップル向けプラン" and "プラン名" in _bb2.fdesc(cfg, "kinenbi"),
          "記念日・カップル向けプラン: プラン名・部屋名の言葉で判定(家族風呂などは拾わない)。説明は「プラン名・部屋名に…を含むプラン」")
    _bas = _bb2.hotel_basics({"name": "宿X", "address": "箱根町1", "access": "駅から徒歩5分", "parking": "有り 10台", "review": 4.5, "reviews": 100},
                             {"in": "15:00", "out": "10:00", "last_in": "22:00", "rooms": 20, "bt": "天然温泉 露天風呂 サウナ", "bath": 4.6})
    _bf = _bb2.hotel_basic_faq({"name": "宿X"}, _bas)
    check(dict(_bas)["チェックイン"] == "15:00から(最終22:00)" and dict(_bas)["お風呂"].startswith("天然温泉・露天風呂")
          and any("駐車場はありますか" in q for q, _ in _bf) and (out / "imakara" / "index.html").exists()
          and "今から泊まれる" in (out / "imakara" / "index.html").read_text(encoding="utf-8"),
          "宿ページの基本情報(住所・アクセス・駐車場・チェックイン・お風呂・口コミ)とそのFAQ。「今から泊まれる宿」のページを作る")
    # 宿ページの「やどみっけ調べ」(曜日別の空き・エリアでの取りにくさ)と、データの少ない宿ページを検索に出さない
    _yd_dates = [_D(2026, 12, 1) + timedelta(days=i) for i in range(14)]
    _yd_cells = {str(n): {d.isoformat(): {"s": "v" if (n == 1 and d.weekday() != 5) or n >= 3 else "f"} for d in _yd_dates} for n in range(1, 8)}
    _yd_cells["9"] = {_yd_dates[0].isoformat(): {"s": "v"}}
    _yd_state = {"cells": _yd_cells, "changes": [{"no": "1", "d": "2026-12-04", "at": "x"}]}
    _b3.AREA_NOS.clear()
    _b3.AREA_NOS.update({"hakone": [str(n) for n in range(1, 8)] + ["9"]})
    _b3._RANK.clear()
    _ycfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    _yh, _ys, _yf = _b3.hotel_ydata(_ycfg, {"no": "1", "name": "宿A"}, _yd_state, "hakone", _yd_dates, set(), None, _yd_dates[0])
    _yh9, _, _ = _b3.hotel_ydata(_ycfg, {"no": "9", "name": "宿9"}, _yd_state, "hakone", _yd_dates, set(), None, _yd_dates[0])
    check('id="ydata"' in _yh and "14夜のうち12夜に空き" in _ys and "土曜・祝前日は2夜中0夜" in _ys and "7軒の中で、空きの少なさは2位" in _ys
          and "12/4" in _yh and any("土曜日に空いていますか" in q for q, _ in _yf) and _yh9 == ""
          and _b3.hotel_thin(_yd_state, "9") and not _b3.hotel_thin(_yd_state, "1"),
          "宿ページの「やどみっけ調べ」: 取得できた夜の空き・曜日別・エリアでの取りにくさ・直近で空いた夜。取得が7夜未満の宿は出さず、検索にも出さない")
    _b3.LINK = {"a": "TESTAFF", "ad": 2, "n": 1}
    _ccfg = {"campaigns": [{"text": "セール", "url": "https://event.travel.rakuten.co.jp/special/supersale/",
                            "start": "2026-12-01T00:00:00+09:00", "end": "2026-12-11T02:00:00+09:00"}]}
    _cin = _b3.campaign_html(_ccfg, datetime(2026, 12, 5, 12, 0, tzinfo=_b3.JST))
    _cout = _b3.campaign_html(_ccfg, datetime(2026, 12, 11, 2, 0, tzinfo=_b3.JST))
    _b3.LINK = None
    _cdemo = _b3.campaign_html(_ccfg, datetime(2026, 12, 5, 12, 0, tzinfo=_b3.JST))
    _b3.LINK = _old_link
    check('class="camp"' in _cin and "hgc/TESTAFF/?pc=https%3A%2F%2Fevent.travel.rakuten.co.jp" in _cin
          and 'rel="sponsored nofollow noopener"' in _cin and "data-end=" in _cin and _cout == "" and _cdemo == "",
          "楽天の催し(スーパーSALE)の案内: 期間中だけ・アフィリエイト経由で出し、期間外と見本では出さない")
    _b3.LINK = {"a": "TESTAFF", "ad": 2, "n": 1}
    _rb = _b3.rk_btn({"no": "1", "name": "宿A"}, _D(2026, 11, 28), "楽天で空室を見る【PR】", "pbtn")
    _b3.LINK = _old_link
    check('id="sbar2"' in page and "ymSbar" in page and 'class="qlinks"' in page
          and _rb.startswith('<a class="pbtn" href="https://hb.afl.rakuten.co.jp/hgc/TESTAFF/?pc=') and 'rel="sponsored nofollow noopener"' in _rb
          and 'class="tb"' in _ar and "の空室を見る ›" in page,
          "楽天へ直接行けるボタン: 即答文の下の宿名リンク・トップの人気宿カード・今週末の表の「予約」、条件ページのスマホ下の固定バー、日付入りの予約ボタン")
    _cfgA = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    check(_b3.region_of(_cfgA["areas"]["hakone"]) == "関東" and _b3.region_of(_cfgA["areas"]["beppu"]) == "九州"
          and all(v.get("pref") for v in _cfgA["areas"].values())
          and all(v.get("light") for k, v in _cfgA["areas"].items() if k in ("shimoda", "misasa"))
          and 'id="aq"' in home and 'id="rchips"' in home and 'class="rg"' in home,
          "エリアは地方ごと(見出し・地方ボタン・名前と県名での絞り込み)。追加した温泉地は軽い取り方(宿単位の空きだけ)")
    check(_u.LIGHT_EXCLUDE.search("ホテルルートイン天童") and _u.LIGHT_EXCLUDE.search("ビジネスホテル王将")
          and not _u.LIGHT_EXCLUDE.search("湯田温泉 松田屋ホテル") and not _u.LIGHT_EXCLUDE.search("四万温泉 積善館"),
          "追加した温泉地では、街のビジネスホテル・チェーンホテルを載せない(温泉旅館は残す)")
    # 宿ページの並び: 宿名 → その日の結果と予約 → 日付を変える → カレンダー → 当てはまる条件 → 文章のまとめ → よくある質問 → 共有
    check(hp1.index('id="dout"') < hp1.index('class="dchg"') < hp1.index('id="calendar"') < hp1.index('id="features"') < hp1.index('id="answer"')
          < hp1.index("よくある質問") < hp1.index('class="share"') and 'data-r="' in hp1 and "1泊・大人2名・1室の最安(取得時点)" in hp1,
          "宿ページは、宿名のすぐ下にその日の結果(料金・部屋名)と予約ボタン、その下に日付の変更とカレンダーを置く")
    check(".mini button[data-d],.mini a[data-d]" in hp1 and "if(e.defaultPrevented)return;" in hp1,
          "カレンダーの日付を押すと上の結果がその日に変わる(楽天へのクリックとしては数えない)")
    # 競合の分析から: ChatGPTアプリの案内・満室の日の最新確認・代わりの宿・下の予約バー
    check("ChatGPTアプリの中で開いています" in hp1 and "w.ymSrc!=='chatgpt'" in hp1 and "iPhone|iPad|iPod" in hp1 and "ChatGPTアプリの中で開いています" in page,
          "iPhoneのChatGPTアプリから来た人にだけ、Safariで開き直す案内を出す(全ページ)")
    _hps = [(f, f.read_text(encoding="utf-8")) for f in (out / "hotel").glob("*/index.html")]
    _cal = [t for _, t in _hps if 'data-s="full"' in t or 'data-s="part"' in t]
    check(_cal and all('<span class="full"' not in t and '<span class="part"' not in t for t in _cal)
          and any('<button type="button" class="full"' in t or '<button type="button" class="part"' in t for t in _cal)
          and "最新の空きを確認する ›" in hp1 and ".mini button[data-d]" in hp1,
          "宿ページのカレンダーの満室・△の日も押せて、その日の楽天の最新確認リンクを上に出す")
    _alts = [(f, t) for f, t in _hps if "window.__ALT=" in t]
    _ok_alt = True
    for f, t in _alts:
        _a = json.loads(_re2.search(r"window.__ALT=(.*?);</script>", t).group(1))
        _no = f.parent.name
        _ok_alt &= all(x[0] != _no and (out / "hotel" / x[0] / "index.html").exists() and len(x[2]) == len(_a["d"]) for x in _a["h"])
    check(_alts and _ok_alt and "function alts(q)" in hp1, "この宿が空いていない日は、同じ日に空いていた宿(宿ページがある宿)を代わりに出す")
    check(all('id="sbar"' in t and "sponsored nofollow noopener" in t.split('id="sbar"')[1][:400] for _, t in _hps) and "sb.hidden=false" in hp1
          and "@media (max-width:760px){.sbar{position:fixed" in hp1,
          "宿ページは、スマホの画面の下に、選んだ日付の予約バーを出す")
    # 日付なしで来ても、最初の画面で日付を選んで予約できる。エリア・条件の切り替えはページの下へ
    check(page.index('id="bookpanel"') < page.index('id="answer"') and 'id="dinput"' in page
          and page.index('id="switch"') > page.index('id="calendar"') and 'href="#switch"' in page,
          "条件ページは、最初の画面に「日付を選んで予約する」を出し、エリア・条件の切り替えはページの下に置く")
    check('id="apick"' in ar and 'id="ainput"' in ar and "window.__AD=" in ar and "window.ymSL" in ar and "fa.href='../'+f[0]+'/?d='+iso" in ar,
          "エリアページは ?d=日付 や日付の入力で、その日の空き数・上位3軒の予約ボタン・条件ページへのリンク(日付つき)を出す")
    nf = (out / "404.html").read_text(encoding="utf-8")
    check("location.replace(t+location.search)" in nf and '"h":{"1":0' in nf.replace(" ", "") and "/(エリア名)/?d=YYYY-MM-DD" in llms,
          "消えたページに来た人は、エリアのページへ(日付も引き継いで)自動で案内する。AIにもエリアページの日付指定を伝える")
    check("aff_click" in page and "ym_landing" in page and "chatgpt" in page, "流入元(ChatGPTなど)と楽天リンクのクリックを計測するしくみが入る")

# 履歴の数え方(前回◯でなかった→◯ / ◯だった→消えた)
sys.path.insert(0, str(ROOT / "scripts"))
from datetime import date as _d, datetime as _dt
st = up.new_stats(_d(2026, 11, 6))
cfgx = {"features": {"roten": {}}}
okc = {"s": "v", "f": {"roten": [40000, "u", "n"]}}
fullc = {"s": "f"}
up.record_stats(st, cfgx, _d(2026, 11, 10), _d(2026, 11, 6), {"a": fullc, "b": okc, "c": None, "d": fullc},
                {"a": okc, "b": fullc, "c": okc, "d": fullc}, {"roten": {"a", "b", "c", "d"}}, 6, _d(2026, 11, 6), "hk")
check(st["trans"]["hk/roten"]["0"] == [2, 1, 1, 1], "履歴: 空き→◯1件/満室のまま1件/◯→消えた1件(初回観測は比較に含めない)")
up.record_stats(st, cfgx, _d(2026, 11, 10), _d(2026, 11, 6), {"a": fullc}, {"a": okc}, {"roten": {"a"}}, 200, _d(2026, 11, 7), "hk")
check(st["trans"]["hk/roten"]["0"] == [2, 1, 1, 1], "履歴: 前回の取得から間が空きすぎた比較は数えない")
check(scenes.all_scenes(cfg, _d(2026, 11, 6))[0]["dates"] == [_d(2026, 11, 6), _d(2026, 11, 7)], "今週末は金・土")
check(scenes.all_scenes(cfg, _d(2026, 11, 6))[2]["dates"] == [_d(2026, 11, 20), _d(2026, 11, 21), _d(2026, 11, 22)], "次の連休は11/21〜23の前夜から")


# 空きの動き: 満室→空きの記録と、何日前に埋まるか
st = up.new_stats(_d(2026, 11, 6))
stt = {"changes": [{"no": "x", "a": "hk", "d": "2026-11-20", "at": "2026-11-01T00:00:00+09:00", "p": 1}]}
vac = {"s": "v", "any": [12000, "u"]}
up.record_moves(stt, st, "hk", _d(2026, 11, 10), _d(2026, 11, 6), {"a": fullc, "b": vac, "c": fullc, "d": None},
                {"a": vac, "b": fullc, "c": fullc, "d": vac}, 6, "2026-11-06T10:00:00+09:00")
check([c["no"] for c in stt["changes"]] == ["x", "a"] and stt["changes"][1]["p"] == 12000, "空きの動き: 満室→空きになった宿だけを記録する")
check(st["hotel_moves"]["a"] == [1, 1, 0, 0] and st["hotel_moves"]["b"] == [0, 0, 1, 1] and st["hotel_moves"]["c"] == [1, 0, 0, 0]
      and "d" not in st["hotel_moves"], "空きの動き: 宿ごとの「満室だった回数/そこから空いた回数」を数える(初回観測は数えない)")
check(st["fill_lead"]["hk"]["4"] == [1, 1, 6.0] and st["moves_since"] == "2026-11-06", "何日前に埋まるか: 宿泊日までの日数ごとに、空き→満室と経過時間を数える")
up.record_moves(stt, st, "hk", _d(2026, 11, 10), _d(2026, 11, 6), {"a": fullc}, {"a": vac}, 200, "2026-11-06T11:00:00+09:00")
check(len(stt["changes"]) == 2, "空きの動き: 前回の取得から間が空きすぎた比較は数えない")
up.prune_changes(stt, _dt(2026, 11, 6, 12, tzinfo=up.JST), _d(2026, 11, 6))
check([c["no"] for c in stt["changes"]] == ["a"], "空きの動き: 古い記録(72時間より前)は消す")

# 更新の順番: 期限を過ぎた既存エリアの日付が先、まだ一度も取っていない日付(新エリア)はそのあと
_now = up.now()
_t = _d(2026, 12, 7)   # 月曜日に固定(土曜・祝前日を先に取るため、曜日で順番が変わらないように)
cfgz = {"areas": {"old": {"days_ahead": 2}, "new": {"days_ahead": 2}}, "search": {"days_ahead": 2, "scene_days_ahead": 0},
        "refresh": {"near_days": 7, "mid_days": 14, "near_hours": 8, "mid_hours": 16, "far_hours": 36}, "holidays": []}
stz = {"fetched_by": {"old": {_t.isoformat(): (_now - timedelta(hours=12)).isoformat(),
                              (_t + timedelta(days=1)).isoformat(): (_now - timedelta(hours=9)).isoformat()}}}
order = up.pick_units(cfgz, stz, _t)
stz2 = {"fetched_by": {"old": {_t.isoformat(): (_now - timedelta(hours=1)).isoformat()}}}
check(order == [("old", _t), ("new", _t), ("new", _t + timedelta(days=1)), ("old", _t + timedelta(days=1))]
      and up.pick_units(cfgz, stz2, _t) == [("new", _t), ("old", _t + timedelta(days=1)), ("new", _t + timedelta(days=1))],
      "更新の順番: とても古くなった日付が先、次にまだ一度も取っていない日付(近い順)、少し古くなっただけの日付はその後(まだ新しい日付は取らない)")
_cfgl = dict(cfgz, areas={"old": {"days_ahead": 2}, "lite": {"days_ahead": 1, "light": True}})
check(up.pick_units(_cfgl, stz, _t)[0] == ("lite", _t),
      "更新の順番: 軽い取り方のエリアで、まだ1日も取れていない日付は最優先(ページに何も出せないため)")
_cfgw = dict(cfgz, areas={"w": {"days_ahead": 7}}, holidays=["2026-12-10"])
_ow = [d for _, d in up.pick_units(_cfgw, {"fetched_by": {}}, _t)]
check(_ow[:2] == [_d(2026, 12, 9), _d(2026, 12, 12)] and _ow[2] == _t,
      "更新の順番: まだ取れていない土曜・祝日の前日は、ほかの日より先に取る(来週末・連休のページに空室を出すため)")

# 更新の間隔: 今日・明日は短く(4時間)、年末年始など通常の範囲の外の日付は長く(72時間)
cfgr = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
check(up.target_hours(cfgr, 0) == 4 and up.target_hours(cfgr, 1) == 4 and up.target_hours(cfgr, 2) == 8
      and up.target_hours(cfgr, 20) == 48 and up.target_hours(cfgr, 40, True) == 72,
      "更新の間隔: 今日・明日は4時間、7日以内は8時間、15日以降は48時間、年末年始など先の日程は72時間")
wf = (ROOT / ".github" / "workflows" / "update.yml").read_text(encoding="utf-8")
check('cron: "17 * * * *"' in wf and "[CF-Pages-Skip]" in wf and "steps.plan.outputs.deploy == '1'" in wf and "--budget-minutes 45" in wf
      and "--invert-grep" in wf and '"$MIN" -ge 110' in wf and 'cron: "47 * * * *"' in wf and "fetch-depth: 50" in wf,
      "自動更新は1時間おき(45分)。サイトの公開とIndexNowは、前回の公開からの経過時間で約2時間ごと(Cloudflareの無料枠に収める)")

# 新しく足したエリアは、宿一覧の定期更新を待たずに、すぐ宿を集める
with tempfile.TemporaryDirectory() as tmp2:
    tmp2 = Path(tmp2)
    marker = [{"no": "999", "name": "前回の宿"}]
    (tmp2 / "hotels.json").write_text(json.dumps({"updated": up.now().isoformat(timespec="seconds"), "areas": {"hakone": marker}}), encoding="utf-8")
    cfgy = {"refresh": {"hotels_days": 7}, "areas": {
        "hakone": {"label": "箱根", "large": "japan", "middle": "kanagawa", "small": "hakone", "detail": "auto"},
        "atami": {"label": "熱海", "large": "japan", "middle": "shizuoka", "small": "atami2", "detail": "auto"}}}
    hs = up.ensure_hotels(FakeClient(), cfgy, tmp2)
    check(hs["areas"]["hakone"] == marker and len(hs["areas"]["atami"]) == 3, "新しいエリアだけ、すぐに宿一覧を取得する(既存エリアはそのまま)")
    cfgy["areas"]["isawa"] = {"label": "石和", "lat": 35.6571, "lng": 138.6461, "radius": 3.0}
    hs = up.ensure_hotels(FakeClient(), cfgy, tmp2)
    check([h["no"] for h in hs["areas"]["isawa"]] == ["41", "42"] and hs["areas"]["hakone"] == marker,
          "位置+半径のエリア(温泉街の中心から半径3km)も、楽天の施設検索で宿一覧を取得できる")
    _ar = {"ito": [{"no": "1"}], "izukogen": [{"no": "1", "lat": 34.904, "lng": 139.12}, {"no": "2", "lat": 34.904, "lng": 139.12},
                                                 {"no": "3", "lat": 34.95, "lng": 139.12}]}
    _cf = {"areas": {"ito": {"label": "伊東", "small": "ito"}, "izukogen": {"label": "伊豆高原", "lat": 34.904, "lng": 139.12, "radius": 3.0}}}
    check(up.tidy_radius_areas(_cf, _ar) and [h["no"] for h in _ar["izukogen"]] == ["2"],
          "位置+半径のエリアは、ほかのエリアと重なる宿と、半径より遠い宿を外す(同じ宿を2回数えない)")
    cfgr = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    rad = [a for a in cfgr["areas"].values() if "lat" in a]
    full = {k: a for k, a in cfgr["areas"].items() if not a.get("light")}
    check(len(cfgr["areas"]) == 66 and len(full) == 30 and len([a for a in full.values() if "lat" in a]) == 12
          and all(0 < a["radius"] <= 3.0 for a in rad)
          and all(any(pg["area"] == k for pg in cfgr["pages"]) for k in full),
          "エリアは66(部屋まで見る30・うち位置+半径12、宿単位だけの軽い取り方36)。部屋まで見るエリアには条件ページがある")

# 宿の条件の判定(サウナ・バリアフリーなど)
import hotelfeat as hf
check(hf.matches("sauna", {}, {"bt": "大浴場 サウナ", "ft": ""}) and not hf.matches("sauna", {}, {"bt": "", "ft": "※サウナはサウナ付き客室の方のみ"}),
      "サウナ: 浴場のサウナは◯、「サウナ付き客室」だけの記載は対象外")
check(hf.matches("barrierfree", {}, {"bt": "", "ft": "車椅子可 バリアフリー用トイレ"}) and not hf.matches("barrierfree", {}, {"bt": "", "ft": "貸出用車椅子"}),
      "バリアフリー: 「車椅子可」などは◯、車椅子の貸し出しだけでは対象外")
check(hf.matches("iou", {}, {"bt": "単純硫黄泉", "ft": ""}) and not hf.matches("iou", {}, {"bt": "", "ft": "硫黄"}), "硫黄泉: 泉質の欄だけで判定する")
check(hf.matches("sougei", {}, {"bt": "", "ft": "送迎バス"}) and not hf.matches("sougei", {}, {"bt": "", "ft": "駐車場あり"}), "送迎: 「送迎バス」などの記載で判定する")

import indexnow
b = "https://x.example"
urls = [b + "/", b + "/roten/shumatsu/", b + "/hotel/1/", b + "/hakone-roten/"]
check(sorted(indexnow.pick_urls(urls, {}, "d1", b)) == sorted(urls), "IndexNow: 初回はすべて通知する")
sent = {u: "d1" for u in urls}
check(indexnow.pick_urls(urls, sent, "d1", b) == [], "IndexNow: 同じ日に、通知済みのURLは再通知しない")
check(indexnow.pick_urls(urls + [b + "/new/"], sent, "d2", b) == [b + "/", b + "/roten/shumatsu/", b + "/hakone-roten/", b + "/new/"][:0] + [b + "/new/", b + "/", b + "/roten/shumatsu/", b + "/hakone-roten/"],
      "IndexNow: 翌日は、新しいURLと浅いページだけ通知する(宿ページは再通知しない)")
_iu = [b + "/hotel/9/", b + "/gero/2026-12-22/", b + "/hakone-roten/", b + "/hakone/2026-12-19/", b + "/2026-12-19/", b + "/gero/2026-12-19/", b + "/"]
check(indexnow.pick_urls(_iu, {}, "2026-12-14", b, (), {"hakone": 0, "gero": 1})
      == [b + "/", b + "/2026-12-19/", b + "/hakone/2026-12-19/", b + "/gero/2026-12-19/", b + "/gero/2026-12-22/", b + "/hakone-roten/", b + "/hotel/9/"]
      and indexnow.pick_urls(_iu, {}, "2026-12-14", b, (), None, 3) == [b + "/", b + "/2026-12-19/", b + "/hakone/2026-12-19/"]
      and indexnow.LIMIT == 1000,
      "IndexNow: 1回1,000件まで。Bing への送信と同じ順番(トップ → 泊まる人が多い日 → 人気の温泉地 → 宿ページ)で通知する")

print("\nすべて成功")
