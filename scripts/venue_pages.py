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

EVENTS = {}           # (会場, 日付) -> [公演名, …]。build() が data/events.json から作る
EVENT_NOTE = "公演の日程は変更・中止になることがあります。最新の情報は会場・主催者の公式サイトでご確認ください。"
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


def ev_names(vk, d):
    return EVENTS.get((vk, d.isoformat()), [])


def ev_label(names, n=28):
    """見出しに添える公演名(長いときは短く。複数あるときは「ほか」)"""
    if not names:
        return ""
    t = names[0] if len(names[0]) <= n else names[0][:n] + "…"
    return t + ("ほか" if len(names) > 1 else "")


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


PICK_MIN_REVIEWS = 30   # 「口コミの評価が高い」に選ぶのは、口コミがこの件数以上の宿だけ(件数が少なく点が高いだけの宿を選ばない)

# 日付ページだけで使う見た目(写真つきの並び・並べ替えのボタン・前後の日付)。ページに1回だけ入れる
VCSS = ("<style>.vl{padding:0;margin:0}.vl li{list-style:none;display:grid;grid-template-columns:88px 1fr;gap:4px 12px;"
        "padding:12px 0;border-bottom:1px solid var(--line,#eee)}.vl .vi img{width:88px;height:88px;object-fit:cover;border-radius:8px;"
        "display:block;background:#e9e9e9}.vl .vi.no{background:#f1f1f1;border-radius:8px;width:88px;height:88px}.vl .vb{grid-column:1/-1;"
        "display:flex;gap:8px;flex-wrap:wrap}.vl .vb>*{flex:1;min-width:130px;justify-content:center}.vl .va{display:block;color:var(--sub,#666);"
        "font-size:13px;margin-top:2px}.vs{display:flex;gap:6px;flex-wrap:wrap;margin:4px 0 10px}.vs button{border:1px solid var(--navy,#1d3557);"
        "background:#fff;color:var(--navy,#1d3557);border-radius:999px;padding:6px 14px;font-size:14px;font-weight:700}"
        ".vs button.on{background:var(--navy,#1d3557);color:#fff}.vd{display:flex;gap:6px;overflow-x:auto;padding-bottom:4px}"
        ".vd a,.vd b{flex:0 0 auto;text-align:center;border:1px solid var(--line,#ddd);border-radius:10px;padding:6px 10px;font-size:13px;"
        "text-decoration:none;line-height:1.4}.vd b{background:var(--navy,#1d3557);color:#fff;border-color:var(--navy,#1d3557)}</style>")
# 並べ替え(近い順・安い順・口コミ順)。JavaScriptが動かないときは、近い順のまま
VJS = ("<script>(function(){var u=document.getElementById('vl'),b=document.querySelectorAll('.vs button');if(!u)return;"
       "for(var i=0;i<b.length;i++)b[i].onclick=function(){var k=this.getAttribute('data-k'),a=[].slice.call(u.children);"
       "a.sort(function(x,y){var p=+x.getAttribute('data-'+k),q=+y.getAttribute('data-'+k);return k=='r'?q-p:p-q;});"
       "for(var j=0;j<a.length;j++)u.appendChild(a[j]);for(var j=0;j<b.length;j++)b[j].className=(b[j]==this?'on':'');};})();</script>")


def access_txt(h):
    """楽天の「交通アクセス」の文を短く(最初の文・40文字まで)"""
    t = " ".join(str(h.get("access") or "").split())
    for sep in ("。", "/", "／", "、、"):
        t = t.split(sep)[0]
    return t[:40] + ("…" if len(t) > 40 else "")


def picks(rows):
    """選び方別のおすすめ: (選び方, 行, ひとこと) のリスト"""
    out = []
    if rows:
        out.append(("会場にいちばん近い", rows[0], walk_txt(rows[0][0] if rows[0][0] < 99 else None).replace("(", "・").rstrip(")")))
    one = [r for r in rows if r[3]]
    if one:
        r = min(one, key=lambda x: (x[3], x[0]))
        out.append(("1人でいちばん安い", r, f"1人 ¥{r[3]:,}〜"))
    two = [r for r in rows if r[4]]
    if two:
        r = min(two, key=lambda x: (x[4], x[0]))
        out.append(("2人でいちばん安い", r, f"2人1室 ¥{r[4]:,}〜"))
    rv = [r for r in rows if r[2].get("review") and (r[2].get("reviews") or 0) >= PICK_MIN_REVIEWS]
    if rv:
        r = max(rv, key=lambda x: (float(x[2]["review"]), x[2].get("reviews") or 0))
        out.append(("口コミの評価が高い", r, f'★{r[2]["review"]}({r[2].get("reviews") or 0}件)'))
    return out


def picks_html(B, d, rows, aff, demo):
    ps = picks(rows)
    if not ps:
        return "", ""
    trs, txt = [], []
    for lab, r, note in ps:
        u = B.aff_wrap(aff, r[2].get("url")) if not demo else "#"
        nm = B.norm_name(r[2]["name"])
        trs.append(f'<tr><th>{B.esc(lab)}</th><td><a href="{B.esc(B.safe_url(u))}" target="_blank" rel="sponsored nofollow noopener">{B.esc(nm)}</a>'
                   f'<br><small class="sub">{B.esc(note)}</small></td></tr>')
        txt.append(f"{lab}のは{nm}({note})")
    summ = f"{B.jp_day(d)}の選び方別のおすすめ: " + "、".join(txt) + "。"
    return (f'<section class="card" id="osusume"><h2>選び方別のおすすめ({B.esc(B.jp_day(d))})</h2><p>{B.esc(summ)}</p>'
            '<div class="scroll"><table class="stat"><tbody>' + "".join(trs) + '</tbody></table></div></section>'), summ


def near_dates_html(B, v, vdata, d, dates):
    """前後3日の空きの数(押すとその日へ)"""
    i = dates.index(d)
    cells = []
    for x in dates[max(0, i - 3): i + 4]:
        n1, _, n2, _ = day_sum(rows_for(B, v, vdata, x.isoformat()))
        lab = f"{x.month}/{x.day}({B.WD[x.weekday()]})<br>{max(n1, n2)}軒" + ("<br>★公演" if ev_names(v["key"], x) else "")
        cells.append(f"<b>{lab}</b>" if x == d else f'<a href="../{x.isoformat()}/">{lab}</a>')
    return ('<section class="card"><h2>前後の日の空き</h2><div class="vd">' + "".join(cells)
            + '</div><p class="legend">空いているホテルの数(1人・2人の多いほう)。日付を押すと、その日の一覧に移ります。★公演は、会場で公演が予定されている日です。</p></section>')


def date_table(B, v, d, rows, aff, demo):
    """写真つきで1軒ずつ並べる(写真 → 宿名・距離・駅・口コミ・アクセス → 1人・2人のボタン)。並べ替えのボタンつき"""
    lis = []
    for dist, no, h, p1, p2 in rows:
        u = B.safe_url(B.aff_wrap(aff, h.get("url")) if not demo else "#")
        img = B.safe_url(h.get("img")) if h.get("img") else "#"
        pic = (f'<a class="vi" href="{B.esc(u)}" target="_blank" rel="sponsored nofollow noopener" tabindex="-1">'
               f'<img src="{B.esc(img)}" alt="" width="88" height="88" loading="lazy" decoding="async"></a>' if img != "#" else '<span class="vi no"></span>')
        meta = [f"会場から{walk_txt(dist if dist < 99 else None)}"]
        if station_txt(h):
            meta.append(f"最寄り: {station_txt(h)}")
        if h.get("review"):
            meta.append(f'口コミ★{h["review"]}({h.get("reviews") or 0}件)')
        acc = access_txt(h)
        price = p1 or p2 or 10 ** 7
        lis.append(f'<li data-d="{dist:.3f}" data-p="{price}" data-r="{float(h.get("review") or 0):.2f}">{pic}<div>'
                   f'<a href="{B.esc(u)}" target="_blank" rel="sponsored nofollow noopener"><b>{B.esc(B.norm_name(h["name"]))}</b></a>'
                   f'<small class="va">{B.esc(" ・ ".join(meta))}</small>'
                   + (f'<small class="va">{B.esc(acc)}</small>' if acc else "")
                   + f'</div><div class="vb">{book_btn(B, aff, no, d, 1, p1, demo)}{book_btn(B, aff, no, d, 2, p2, demo)}</div></li>')
    return (VCSS + '<div class="vs"><button class="on" data-k="d">近い順</button><button data-k="p">安い順</button><button data-k="r">口コミ順</button></div>'
            '<ul class="vl" id="vl">' + "".join(lis) + '</ul><p class="legend">料金は1泊1部屋の合計の最安(取得時点の楽天トラベルの掲載額)。'
            'ボタンを押すと、その日・その人数を選んだ楽天トラベルのプラン一覧が開きます。「安い順」は1人の料金(1人で空きがない宿は2人の料金)で並べます。'
            '会場からの距離は直線距離で、徒歩の分数は1分80mで計算した目安です。アクセスは楽天トラベルの施設情報より。</p>' + VJS)


def render_date(B, cfg, vk, v, d, vdata, aff, demo, holidays, dates):
    site = cfg["site"]
    dk = d.isoformat()
    rec = vdata["v"][vk].get(dk) or {}
    rows = rows_for(B, v, vdata, dk)
    n1, l1, n2, l2 = day_sum(rows)
    qans = sum_sentence(B, v, d, rows, holidays, rec)
    evs = ev_names(vk, d)
    nxt = ev_names(vk, d + B.timedelta(days=1))
    if evs:
        qans = f"{B.jp_day(d)}は、{short(v)}で「{'」「'.join(evs)}」が予定されています。" + qans
    elif nxt:
        qans = f"翌日の{B.jp_day(d + B.timedelta(days=1))}は、{short(v)}で「{'」「'.join(nxt)}」が予定されています(前泊の目安)。" + qans
    title = f"{B.jp_day(d)}に{short(v)}周辺で空いているホテル(" + (f"{ev_label(evs)}の日・" if evs else "") + "1人・2人)"
    canonical = f"{site['url'].rstrip('/')}/live/{vk}/{dk}/"
    i = dates.index(d)
    nav = []
    if i > 0:
        nav.append(f'<a href="../{dates[i - 1].isoformat()}/">‹ {B.esc(B.jp_day(dates[i - 1]))}</a>')
    nav.append(f'<a href="../">{B.esc(short(v))}の日付の一覧</a>')
    if i + 1 < len(dates):
        nav.append(f'<a href="../{dates[i + 1].isoformat()}/">{B.esc(B.jp_day(dates[i + 1]))} ›</a>')
    pk_html, pk_txt = picks_html(B, d, rows, aff, demo)
    faq = [(f"{B.jp_day(d)}に{short(v)}の近くで泊まれるホテルはありますか?", qans),
           (f"{short(v)}の近くのホテルの料金はいくらですか?",
            (f"{B.jp_day(d)}は、1人なら最安{B.yen_full(l1)}〜、" if l1 else f"{B.jp_day(d)}は、1人では空きがなく、")
            + (f"2人1室なら最安{B.yen_full(l2)}〜です(1泊・取得時点)。" if l2 else "2人1室では空きがありません(取得時点)。"))]
    if evs:
        faq.insert(0, (f"{B.jp_day(d)}の{short(v)}の公演に行きます。近くで泊まれるホテルはありますか?", qans))
    if pk_txt:
        faq.append((f"{B.jp_day(d)}に{short(v)}の近くで泊まるなら、どのホテルがおすすめですか?", pk_txt))
    faq.append(("空きの情報はどのくらい新しいですか?",
                f"{asof_txt(B, rec)[0]}に楽天トラベルから取得した空室です。近い日付ほど頻繁に取り直しています。予約の前に、楽天トラベルの画面で最新の空きをご確認ください。"))
    inner = (f'<div class="hero"><div class="crumb"><a href="../../../">{B.esc(site["name"])}</a> › <a href="../../">ライブ会場・テーマパーク周辺</a> › '
             f'<a href="../">{B.esc(short(v))}</a> › {B.esc(B.jp_day(d))}</div><h1>{B.esc(title)}</h1>'
             f'<p class="qans" id="qans">{B.esc(qans)}</p>'
             + (f'<p class="legend">{B.esc(EVENT_NOTE)}</p>' if evs or nxt else "") + '</div>'
             + pk_html + near_dates_html(B, v, vdata, d, dates)
             + f'<section class="card"><h2>{B.esc(B.jp_day(d))}に空いているホテル({len(rows)}軒)</h2>'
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
        evn = ev_names(vk, d)
        trs.append(f'<tr><td><a href="./{d.isoformat()}/">{"<b>" if we else ""}{B.esc(B.jp_day(d))}{"</b>" if we else ""}</a>'
                   + (f'<br><small class="sub">★{B.esc(ev_label(evn, 20))}</small>' if evn else "") + '</td>'
                   f'<td>{f"{n1}軒・{B.yen_full(l1)}〜" if n1 else "空きなし"}</td><td>{f"{n2}軒・{B.yen_full(l2)}〜" if n2 else "空きなし"}</td></tr>')
    title = f"{short(v)}周辺で空いているホテル(日付ごと・1人・2人)"
    # これからの公演(公演の日のページがあれば、そこへ)
    have = {d.isoformat() for d in dates}
    ups = sorted((dk, n) for (k, dk), ns in EVENTS.items() if k == vk and dk >= now.date().isoformat() for n in ns)
    ev_html, ev_txt = "", ""
    if ups:
        lis = []
        for dk, n in ups[:40]:
            d = B.date.fromisoformat(dk)
            lab = f"{B.jp_day(d)} {n}"
            lis.append(f'<li><a href="./{dk}/">{B.esc(lab)}</a></li>' if dk in have else f"<li>{B.esc(lab)}(空室は準備中)</li>")
        ev_html = (f'<section class="card" id="kouen"><h2>{B.esc(short(v))}のこれからの公演と、近くのホテル</h2><ul>{"".join(lis)}</ul>'
                   f'<p class="legend">公演の日を押すと、その日に空いているホテルが開きます(前の日の空きも並べています)。{B.esc(EVENT_NOTE)}</p></section>')
        ev_txt = f"{short(v)}では、" + "、".join(f"{B.jp_day(B.date.fromisoformat(dk))}に「{n}」" for dk, n in ups[:3]) + "などが予定されています。"
    faq = [(f"{short(v)}の近くで、ライブや遊びに行く日に空いているホテルはどこですか?",
            "日付の一覧から、泊まる日を選ぶと、その日に空いているホテルを会場に近い順に確認できます。" + qans),
           (f"{short(v)}の近くのホテルは、どのあたりにありますか?",
            f"{v.get('near', '')}などにあります。このページでは、会場から{v.get('radius', 1.5)}km以内(直線距離)の楽天トラベルの宿をまとめています。"),
           ("1人でも泊まれますか?", "はい。1人で泊まる場合と、2人で1部屋に泊まる場合の、それぞれの空きと最安を載せています。")]
    if ev_txt:
        faq.insert(1, (f"{short(v)}では、これからどんな公演がありますか?", ev_txt + "公演の日のページで、近くのホテルの空きを確認できます。" + EVENT_NOTE))
    inner = (f'<div class="hero"><div class="crumb"><a href="../../">{B.esc(site["name"])}</a> › <a href="../">ライブ会場・テーマパーク周辺</a> › {B.esc(short(v))}</div>'
             f'<h1>{B.esc(title)}</h1><p class="qans" id="qans">{B.esc(qans)}</p>'
             f'<p class="legend">{B.esc(kind_word(v))}で{B.esc(short(v))}に行く日に、近くで泊まれるホテルを探せます。'
             f'会場から{B.esc(v.get("radius", 1.5))}km以内({B.esc(v.get("near", ""))}など)の楽天トラベルの空室を、毎日取得しています。</p></div>'
             + ev_html + '<section class="card"><h2>日付ごとの空き(1泊1部屋)</h2><div class="scroll"><table class="stat"><thead><tr><th>泊まる日</th><th>1人</th><th>2人(1室)</th></tr></thead><tbody>'
             + "".join(trs) + '</tbody></table></div><p class="legend">空いているホテルの数と、1泊1部屋の合計の最安(取得時点)。日付を押すと、その日に空いているホテルの一覧が開きます。土日・祝日は太字、★は公演が予定されている日です。</p></section>'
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
    EVENTS.clear()
    for e in (B.load_json(data_dir / "events.json", {}) or {}).get("events", []):
        if e.get("venue") in venues and str(e.get("date", "")) >= today.isoformat() and str(e.get("name", "")).strip():
            EVENTS.setdefault((e["venue"], str(e["date"])), []).append(" ".join(str(e["name"]).split())[:60])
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
