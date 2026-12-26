"""ライブ会場・テーマパークの周りの空いているホテルのページ(/live/)を作る。build.py から呼ぶ。

データは data/venues.json(update.py が楽天トラベルから取得)。
  /live/                 会場の一覧
  /live/<会場>/          会場ごとのページ(日付ごとの空きの数と最安、周りの宿の一覧)
  /live/<会場>/<日付>/   日付ページ(その日に空いている宿を、会場から近い順に。1人・2人の最安と予約リンク)
宿ごとのページは作らない(ファイル数をおさえるため)。宿名・予約ボタンは楽天トラベルへ直接つなぐ。
"""
import math
import shutil
from datetime import date, datetime

WALK_M_PER_MIN = 80   # 徒歩の分数の目安(不動産の表示と同じ、1分=80m)。直線距離からの目安


def km(lat1, lng1, lat2, lng2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def dist_of(v, h):
    try:
        return km(v["lat"], v["lng"], float(h["lat"]), float(h["lng"]))
    except (TypeError, ValueError, KeyError):
        return None


def walk_txt(d):
    if d is None:
        return "—"
    m = max(1, math.ceil(d * 1000 / WALK_M_PER_MIN))
    return f"約{d:.1f}km(徒歩約{m}分)" if m <= 30 else f"約{d:.1f}km"


def short(v):
    return v.get("short") or v["label"]


def kind_word(v):
    return "テーマパーク" if v.get("kind") == "park" else "ライブ・イベント"


def rows_for(B, v, vdata, dk):
    """その日に空きのある宿: [(距離, 施設番号, 宿, 1人の最安, 2人の最安)] を近い順に"""
    rec = vdata.get("v", {}).get(v["key"], {}).get(dk) or {}
    one, two = rec.get("1", {}), rec.get("2", {})
    out = []
    for no in set(one) | set(two):
        h = vdata.get("hotels", {}).get(no)
        if not h:
            continue
        d = dist_of(v, h)
        if d is not None and d > float(v.get("radius", 1.5)) + 0.05:
            continue
        out.append((d if d is not None else 99, no, h, one.get(no), two.get(no)))
    out.sort(key=lambda x: (x[0], x[1]))
    return out


def day_sum(rows):
    p1 = sorted(r[3] for r in rows if r[3])
    p2 = sorted(r[4] for r in rows if r[4])
    return len(p1), (p1[0] if p1 else None), len(p2), (p2[0] if p2 else None)


def asof_txt(B, rec):
    t = B.parse_dt(rec.get("t", "")) if rec else None
    return (f"{t.year}年{t.month}月{t.day}日{t:%H:%M}時点", t) if t else ("", None)


def sum_sentence(B, v, d, rows, holidays, rec):
    n1, l1, n2, l2 = day_sum(rows)
    at, _ = asof_txt(B, rec)
    r = v.get("radius", 1.5)
    if not n1 and not n2:
        return (f"{B.jp_day(d)}に{short(v)}から{r}km以内で空いているホテルは、楽天トラベルでは見つかりませんでした"
                f"({at}・1泊1部屋)。範囲を広げて探すか、日付を変えてみてください。")
    s = f"{B.jp_day(d)}に{short(v)}から{r}km以内で空いているホテルは、"
    s += f"1人なら{n1}軒(最安{B.yen_full(l1)}〜)" if n1 else "1人では空きなし"
    s += f"、2人なら{n2}軒(2人1室の最安{B.yen_full(l2)}〜)です" if n2 else "、2人1室では空きなしです"
    names = [r_[2]["name"] for r_ in rows[:3]]
    if names:
        s += f"。会場に近い順に、{'・'.join(B.norm_name(x) for x in names)}など"
    return s + f"({at}の楽天トラベルの空室データ・1泊1部屋)。"


def station_txt(h):
    st = str(h.get("station") or "").strip()
    if not st:
        return ""
    return st if st.endswith("駅") else st + "駅"


def book_btn(B, aff, no, d, adults, price, demo):
    lab = f"{adults}人"
    if not price:
        return f'<span style="display:inline-flex;align-items:center;min-height:42px;padding:8px 16px;border-radius:10px;background:#eee;color:#888;font-size:15px">{lab} 満室</span>'
    u = B.stay_link(aff, no, d, adults, 1) if not demo else "#"
    return (f'<a class="cta" style="min-height:42px;padding:8px 16px;font-size:15px" href="{B.esc(u)}" target="_blank" rel="sponsored nofollow noopener">'
            f'{lab} {B.esc(B.yen_full(price))}〜</a>')


def date_table(B, v, d, rows, aff, demo):
    """スマホでも読みやすいよう、表ではなく1軒ずつの並びにする(宿名 → 距離・駅・口コミ → 1人・2人のボタン)"""
    lis = []
    for dist, no, h, p1, p2 in rows:
        u = B.aff_wrap(aff, h.get("url")) if not demo else "#"
        meta = [f"会場から{walk_txt(dist if dist < 99 else None)}"]
        if station_txt(h):
            meta.append(f"最寄り: {station_txt(h)}")
        if h.get("review"):
            meta.append(f'口コミ★{h["review"]}({h.get("reviews") or 0}件)')
        lis.append(f'<li style="padding:.7em 0;border-bottom:1px solid #eee;list-style:none">'
                   f'<a href="{B.esc(B.safe_url(u))}" target="_blank" rel="sponsored nofollow noopener"><b>{B.esc(B.norm_name(h["name"]))}</b></a>'
                   f'<br><small class="sub">{B.esc(" ・ ".join(meta))}</small>'
                   f'<div style="display:flex;gap:.5em;margin-top:.4em;flex-wrap:wrap">{book_btn(B, aff, no, d, 1, p1, demo)}{book_btn(B, aff, no, d, 2, p2, demo)}</div></li>')
    return ('<ul style="padding:0;margin:0">' + "".join(lis) + '</ul><p class="legend">料金は1泊1部屋の合計の最安(取得時点の楽天トラベルの掲載額)。'
            'ボタンを押すと、その日・その人数を選んだ楽天トラベルのプラン一覧が開きます。会場からの距離は直線距離で、徒歩の分数は1分80mで計算した目安です。</p>')


def render_date(B, cfg, vk, v, d, vdata, aff, demo, holidays, dates):
    site = cfg["site"]
    dk = d.isoformat()
    rec = vdata["v"][vk].get(dk) or {}
    rows = rows_for(B, v, vdata, dk)
    n1, l1, n2, l2 = day_sum(rows)
    qans = sum_sentence(B, v, d, rows, holidays, rec)
    title = f"{B.jp_day(d)}に{short(v)}周辺で空いているホテル(1人・2人)"
    canonical = f"{site['url'].rstrip('/')}/live/{vk}/{dk}/"
    i = dates.index(d)
    nav = []
    if i > 0:
        nav.append(f'<a href="../{dates[i - 1].isoformat()}/">‹ {B.esc(B.jp_day(dates[i - 1]))}</a>')
    nav.append(f'<a href="../">{B.esc(short(v))}の日付の一覧</a>')
    if i + 1 < len(dates):
        nav.append(f'<a href="../{dates[i + 1].isoformat()}/">{B.esc(B.jp_day(dates[i + 1]))} ›</a>')
    faq = [(f"{B.jp_day(d)}に{short(v)}の近くで泊まれるホテルはありますか?", qans),
           (f"{short(v)}の近くのホテルの料金はいくらですか?",
            (f"{B.jp_day(d)}は、1人なら最安{B.yen_full(l1)}〜、" if l1 else f"{B.jp_day(d)}は、1人では空きがなく、")
            + (f"2人1室なら最安{B.yen_full(l2)}〜です(1泊・取得時点)。" if l2 else "2人1室では空きがありません(取得時点)。")),
           ("空きの情報はどのくらい新しいですか?",
            f"{asof_txt(B, rec)[0]}に楽天トラベルから取得した空室です。近い日付ほど頻繁に取り直しています。予約の前に、楽天トラベルの画面で最新の空きをご確認ください。")]
    inner = (f'<div class="hero"><div class="crumb"><a href="../../../">{B.esc(site["name"])}</a> › <a href="../../">ライブ会場・テーマパーク周辺</a> › '
             f'<a href="../">{B.esc(short(v))}</a> › {B.esc(B.jp_day(d))}</div><h1>{B.esc(title)}</h1>'
             f'<p class="qans" id="qans">{B.esc(qans)}</p></div>'
             f'<section class="card"><h2>{B.esc(B.jp_day(d))}に空いているホテル({len(rows)}軒・会場に近い順)</h2>'
             + (date_table(B, v, d, rows, aff, demo) if rows else "<p>この日は、範囲内で空いているホテルが見つかりませんでした。</p>")
             + f'<p class="sub">{" ・ ".join(nav)}</p></section>' + B.faq_html(faq))
    ld = [B.breadcrumb_ld([(site["name"], site["url"].rstrip("/") + "/"), ("ライブ会場・テーマパーク周辺", f"{site['url'].rstrip('/')}/live/"),
                           (short(v), f"{site['url'].rstrip('/')}/live/{vk}/"), (B.jp_day(d), canonical)]), B.faq_ld(faq)]
    desc = qans[:120]
    return B.shell(cfg, demo, "../../../", f"{title} | {site['name']}", desc, canonical, inner, ld=ld)


def render_venue(B, cfg, vk, v, vdata, aff, demo, holidays, dates, now):
    site = cfg["site"]
    canonical = f"{site['url'].rstrip('/')}/live/{vk}/"
    sums = []
    for d in dates:
        rows = rows_for(B, v, vdata, d.isoformat())
        sums.append((d, rows, day_sum(rows)))
    # 冒頭の答え: 次の土曜日(なければ最初の日)
    pick = next((x for x in sums if x[0].weekday() == 5), sums[0] if sums else None)
    qans = sum_sentence(B, v, pick[0], pick[1], holidays, vdata["v"][vk].get(pick[0].isoformat())) if pick else ""
    trs = []
    for d, rows, (n1, l1, n2, l2) in sums:
        we = d.weekday() >= 5 or d.isoformat() in holidays
        trs.append(f'<tr><td><a href="./{d.isoformat()}/">{"<b>" if we else ""}{B.esc(B.jp_day(d))}{"</b>" if we else ""}</a></td>'
                   f'<td>{f"{n1}軒・{B.yen_full(l1)}〜" if n1 else "空きなし"}</td><td>{f"{n2}軒・{B.yen_full(l2)}〜" if n2 else "空きなし"}</td></tr>')
    title = f"{short(v)}周辺で空いているホテル(日付ごと・1人・2人)"
    faq = [(f"{short(v)}の近くで、ライブや遊びに行く日に空いているホテルはどこですか?",
            "日付の一覧から、泊まる日を選ぶと、その日に空いているホテルを会場に近い順に確認できます。" + qans),
           (f"{short(v)}の近くのホテルは、どのあたりにありますか?",
            f"{v.get('near', '')}などにあります。このページでは、会場から{v.get('radius', 1.5)}km以内(直線距離)の楽天トラベルの宿をまとめています。"),
           ("1人でも泊まれますか?", "はい。1人で泊まる場合と、2人で1部屋に泊まる場合の、それぞれの空きと最安を載せています。")]
    inner = (f'<div class="hero"><div class="crumb"><a href="../../">{B.esc(site["name"])}</a> › <a href="../">ライブ会場・テーマパーク周辺</a> › {B.esc(short(v))}</div>'
             f'<h1>{B.esc(title)}</h1><p class="qans" id="qans">{B.esc(qans)}</p>'
             f'<p class="legend">{B.esc(kind_word(v))}で{B.esc(short(v))}に行く日に、近くで泊まれるホテルを探せます。'
             f'会場から{B.esc(v.get("radius", 1.5))}km以内({B.esc(v.get("near", ""))}など)の楽天トラベルの空室を、毎日取得しています。</p></div>'
             '<section class="card"><h2>日付ごとの空き(1泊1部屋)</h2><div class="scroll"><table class="stat"><thead><tr><th>泊まる日</th><th>1人</th><th>2人(1室)</th></tr></thead><tbody>'
             + "".join(trs) + '</tbody></table></div><p class="legend">空いているホテルの数と、1泊1部屋の合計の最安(取得時点)。日付を押すと、その日に空いているホテルの一覧が開きます。土日・祝日は太字です。</p></section>'
             + B.faq_html(faq))
    ld = [B.breadcrumb_ld([(site["name"], site["url"].rstrip("/") + "/"), ("ライブ会場・テーマパーク周辺", f"{site['url'].rstrip('/')}/live/"),
                           (short(v), canonical)]), B.faq_ld(faq)]
    return B.shell(cfg, demo, "../../", f"{title} | {site['name']}", qans[:120], canonical, inner, ld=ld)


def render_index(B, cfg, venues, vdata, demo, holidays, firsts):
    site = cfg["site"]
    canonical = f"{site['url'].rstrip('/')}/live/"
    lis = []
    for vk, v in venues.items():
        d, rows = firsts.get(vk, (None, []))
        n1, l1, n2, l2 = day_sum(rows) if d else (0, None, 0, None)
        txt = (f"{B.jp_day(d)}は1人{n1}軒" + (f"(¥{l1:,}〜)" if l1 else "") + f"・2人{n2}軒" + (f"(¥{l2:,}〜)" if l2 else "")) if d else "準備中"
        lis.append(f'<li><a href="./{vk}/">{B.esc(v["label"])}</a> <small class="sub">({B.esc(v.get("pref", ""))}・{B.esc(kind_word(v))})— {B.esc(txt)}</small></li>')
    title = "ライブ会場・テーマパーク周辺で空いているホテル"
    lead = ("東京ドーム・京セラドーム大阪などのライブ会場や、東京ディズニーリゾート・USJの周りで、"
            "泊まる日に空いているホテルを、1人・2人それぞれの最安と一緒にまとめています(楽天トラベルの空室を毎日取得)。")
    inner = (f'<div class="hero"><div class="crumb"><a href="../">{B.esc(site["name"])}</a> › ライブ会場・テーマパーク周辺</div>'
             f'<h1>{B.esc(title)}</h1><p class="qans">{B.esc(lead)}</p></div>'
             f'<section class="card"><h2>会場を選ぶ</h2><ul>{"".join(lis)}</ul>'
             '<p class="legend">( )内は、次の土曜日に会場の近くで空いているホテルの数と、1泊1部屋の最安です。</p></section>')
    return B.shell(cfg, demo, "../", f"{title} | {site['name']}", lead[:120], canonical, inner,
                   ld=[B.breadcrumb_ld([(site["name"], site["url"].rstrip("/") + "/"), (title, canonical)])])


def build(B, cfg, data_dir, out_dir, now, demo, paths, aff):
    venues = cfg.get("venues") or {}
    shutil.rmtree(out_dir / "live", ignore_errors=True)
    if not venues:
        return 0
    vdata = B.load_json(data_dir / "venues.json", {}) or {}
    vdata.setdefault("v", {})
    vdata.setdefault("hotels", {})
    holidays = set(cfg.get("holidays", []))
    today = now.date()
    n = 0
    firsts, ok = {}, {}
    for vk, v in venues.items():
        v = dict(v, key=vk)
        dd = vdata["v"].get(vk, {})
        dates = sorted(date.fromisoformat(k) for k, x in dd.items() if k >= today.isoformat() and x.get("t"))
        if not dates:
            continue
        ok[vk] = v
        for d in dates:
            B.write_page(out_dir, f"live/{vk}/{d.isoformat()}", render_date(B, cfg, vk, v, d, vdata, aff, demo, holidays, dates))
            paths.append(f"live/{vk}/{d.isoformat()}/")
            n += 1
        B.write_page(out_dir, f"live/{vk}", render_venue(B, cfg, vk, v, vdata, aff, demo, holidays, dates, now))
        paths.append(f"live/{vk}/")
        sat = next((d for d in dates if d.weekday() == 5), dates[0])
        firsts[vk] = (sat, rows_for(B, v, vdata, sat.isoformat()))
        n += 1
    if ok:
        B.write_page(out_dir, "live", render_index(B, cfg, ok, vdata, demo, holidays, firsts))
        paths.append("live/")
        n += 1
    return n
