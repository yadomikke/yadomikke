"""温泉地のイベント(花火大会・祭り・桜まつりなど)の日に空いている宿のページ(/event/)

- /event/           これからのイベントの一覧(日付の順)
- /event/<slug>/    イベントごと: 開催日ごとの空きの数と最安、口コミの高い空き宿、各日の日付ページへのリンク
温泉地の日付ページ(/<温泉地>/<日付>/)には、build.py がイベント名を添える(見出し・冒頭の1文・よくある質問)。
イベントの一覧は data/events.json の area のある行(scenes.load_area_events が読む)。
"""
import shutil

import scenes

EVENT_NOTE = "イベントの日程は変更・中止になることがあります。最新の情報は主催者・観光協会の公式サイトでご確認ください。"
RAIN_NOTE = "花火大会は、雨や風で中止・延期になることがあります。"
PICK_MIN_REVIEWS = 30


def is_hanabi(ev):
    return "花火" in ev["name"]


def note_for(evs):
    return (RAIN_NOTE if any(is_hanabi(e) for e in evs) else "") + EVENT_NOTE


def day_label(ev, d):
    """日付ページの見出しに添える言い方(1日だけ: 「〇〇の日」、期間: 「〇〇の期間中」)"""
    return f"{ev['name']}の日" if ev["from"] == ev["to"] else f"{ev['name']}の期間中"


def period_txt(B, ev):
    if ev["from"] == ev["to"]:
        return B.jp_day(ev["from"])
    return f"{B.jp_day(ev['from'])}〜{B.jp_day(ev['to'])}"


def groups(cfg, today):
    """同じ温泉地・同じ名前のイベントを1つにまとめる(熱海の花火のように年に何回もあるもの)。
    [{slug, area, name, evs:[…], days:[今日以降の日付…]}] 次の開催日の順"""
    by = {}
    for ev in cfg.get("_area_events", []):
        if ev["to"] < today:
            continue
        g = by.setdefault(ev["slug"], {"slug": ev["slug"], "area": ev["area"], "name": ev["name"], "evs": [], "days": set()})
        g["evs"].append(ev)
        g["days"] |= {d for d in scenes.event_days(ev) if d >= today}
    out = []
    for g in by.values():
        g["days"] = sorted(g["days"])
        g["evs"].sort(key=lambda e: e["from"])
        out.append(g)
    return sorted(out, key=lambda g: (g["days"][0], g["name"]))


def scene_extra(B, cfg, area, d, today):
    """温泉地の日付ページに添える内容: (見出しに添える言葉, 冒頭の1文, イベントページへの案内のHTML, イベント名のリスト)"""
    evs = scenes.area_event_map(cfg, area, today).get(d, [])
    if not evs:
        return "", "", "", []
    alabel = cfg["areas"][area]["label"]
    lab = "・".join(day_label(e, d) for e in evs[:2])
    names = "」「".join(e["name"] for e in evs)
    lead = (f"{B.jp_day(d)}は、{alabel}で「{names}」が予定されています"
            + ("(期間中)" if all(e["from"] != e["to"] for e in evs) else "") + "。")
    links = " ・ ".join(f'<a href="../../event/{B.esc(e["slug"])}/">{B.esc(e["name"])}の日に空いている宿(ほかの日も)</a>' for e in evs[:2])
    html = f'<p class="legend">{links}。{B.esc(note_for(evs))}</p>'
    return lab, lead, html, [e["name"] for e in evs]


def day_row(B, hotels, state, area, d):
    n_chk, ok, ft = B.area_day_info(hotels, state, area, d)
    low = next((p for p, _ in ok if p), None)
    return n_chk, ok, low, ft


def render_event(B, cfg, g, hotels, state, now, demo):
    site = cfg["site"]
    base = site["url"].rstrip("/")
    area = g["area"]
    alabel = cfg["areas"][area]["label"]
    holidays = set(cfg.get("holidays", []))
    canonical = f"{base}/event/{g['slug']}/"
    title = f"{g['name']}" + ("の期間中に" if all(e["from"] != e["to"] for e in g["evs"]) else "の日に") + f"{alabel}で空いている宿・ホテル"
    # 表に出す日: 1日だけの催しは、その日と前の日(前泊)。期間の催しは、期間中の日付ページがある日
    show = []
    for ev in g["evs"]:
        if ev["to"] < now.date():
            continue
        if ev["from"] == ev["to"]:
            for d in (ev["from"] - B.timedelta(days=1), ev["from"]):
                if d >= now.date() and d not in [x for x, _ in show]:
                    show.append((d, d == ev["from"]))
        else:
            for d in scenes.event_days(ev):
                if d >= now.date() and f"{area}/{d.isoformat()}" in B.AREA_DATE_PAGES and d not in [x for x, _ in show]:
                    show.append((d, True))
    show = sorted(show)[:60]
    rows, first = [], None
    for d, main in show:
        n_chk, ok, low, ft = day_row(B, hotels, state, area, d)
        has = f"{area}/{d.isoformat()}" in B.AREA_DATE_PAGES
        lab = B.esc(B.jp_day(d)) + ("" if main else "<br><small class=\"sub\">前の日(前泊)</small>")
        cell = f'<a href="../../{area}/{d.isoformat()}/">{lab}</a>' if has else lab
        if n_chk:
            val = f"{len(ok)}軒" + (f"・{B.yen_full(low)}〜" if low else "") if ok else "空きなし"
        else:
            val = "取得中"
        rows.append(f"<tr><td>{cell}</td><td>{val}</td></tr>")
        if main and n_chk and first is None:
            first = (d, n_chk, ok, low, ft)
    nxt = g["days"][0]
    when = "、".join(period_txt(B, ev) for ev in g["evs"][:6]) + ("など" if len(g["evs"]) > 6 else "")
    if first:
        d, n_chk, ok, low, ft = first
        qans = (f"{g['name']}は、{when}に{alabel}で予定されています。"
                + (f"{B.jp_day(d)}に{alabel}で空きのある宿は{len(ok)}軒" + (f"(最安{B.yen_full(low)}〜)" if low else "") if ok
                   else f"{B.jp_day(d)}は、{alabel}で空きを確認できた宿はありません(キャンセルで空くことがあります)")
                + f"です({B.cond_text(cfg)}・" + (f"{ft.month}月{ft.day}日{ft:%H:%M}時点の" if ft else "") + "楽天トラベルの空室データ)。")
    else:
        qans = f"{g['name']}は、{when}に{alabel}で予定されています。空室は、いま取得を進めています。"
    # 口コミの評価が高い空き宿(次の開催日)
    picks = ""
    pk_txt = ""
    if first and first[2]:
        d = first[0]
        top = sorted([(p, h) for p, h in first[2] if p and (h.get("reviews") or 0) >= PICK_MIN_REVIEWS],
                     key=lambda x: (-float(x[1].get("review") or 0), x[0]))[:5]
        if top:
            picks = (f'<section class="card"><h2>{B.esc(B.jp_day(d))}に空いている、口コミ評価の高い宿</h2><ol class="hl picks">'
                     + "".join(f"<li class='wimg'>{B.thumb_html(h)}<div>{B.name_link(h, d)}<small>★{B.esc(h.get('review'))}"
                               f"(口コミ{(h.get('reviews') or 0):,}件) ・ {B.yen_full(p)}〜 ・ {B.book_a(h, d, '楽天トラベルで空室を見る')}</small></div></li>"
                               for p, h in top) + "</ol></section>")
            pk_txt = "口コミの評価が高い空き宿は、" + "・".join(h["name"] for _, h in top[:3]) + "などです。"
    src = [ev["source"] for ev in g["evs"] if ev.get("source", "").startswith("http")]
    faq = [(f"{g['name']}の日に、{alabel}で泊まれる宿はありますか?", qans + pk_txt),
           (f"{g['name']}はいつですか?", f"{when}に予定されています。" + note_for(g["evs"])),
           (f"{g['name']}の日の宿は、いつ予約すればよいですか?",
            "イベントの日は、ふだんの週末より早く埋まりやすく、料金も高くなりがちです。日程が決まったら、早めに空きを確認するのがおすすめです。"
            "前の日に泊まって、当日に動く方法もあります(前の日の空きも表に載せています)。")]
    inner = (f'<div class="hero"><div class="crumb"><a href="../../">{B.esc(site["name"])}</a> › <a href="../">イベントの日に泊まれる宿</a> › '
             f'{B.esc(g["name"])}</div><h1>{B.esc(title)}</h1><p class="qans" id="qans">{B.esc(qans + pk_txt)}</p>'
             f'<p class="legend">{B.esc(note_for(g["evs"]))}</p></div>'
             f'<section class="card"><h2>{B.esc(g["name"])}の日の空き({B.esc(alabel)}・1泊)</h2><div class="scroll"><table class="stat"><thead><tr>'
             '<th>泊まる日</th><th>空きのある宿・最安</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'
             f'<p class="legend">{B.esc(B.cond_text(cfg))}・条件を問わず、空きを確認できた宿の数と最安(楽天トラベルの掲載額・取得時点)。'
             '日付を押すと、その日に空いている宿の一覧が開きます。</p></section>'
             + picks
             + f'<p class="sub"><a href="../../{area}/">{B.esc(alabel)}の空室(今夜・今週末・日付ごと)</a>'
             + (" ・ 出典: " + " ・ ".join(f'<a href="{B.esc(B.safe_url(u))}" rel="nofollow noopener" target="_blank">主催者・公式サイト</a>' for u in sorted(set(src))[:2]) if src else "")
             + "</p>" + B.faq_html(faq))
    ld = [B.breadcrumb_ld([(site["name"], base + "/"), ("イベントの日に泊まれる宿", f"{base}/event/"), (g["name"], canonical)]), B.faq_ld(faq)]
    return B.shell(cfg, demo, "../../", f"{title}【{B.md(now.date())}更新】 | {site['name']}", (qans + pk_txt)[:150], canonical, inner, ld=ld)


def render_index(B, cfg, gs, now, demo):
    site = cfg["site"]
    base = site["url"].rstrip("/")
    canonical = f"{base}/event/"
    title = "イベントの日に泊まれる宿(花火大会・祭り・桜まつり)"
    lis = []
    for g in gs:
        alabel = cfg["areas"][g["area"]]["label"]
        when = "、".join(period_txt(B, ev) for ev in g["evs"][:3]) + ("など" if len(g["evs"]) > 3 else "")
        lis.append(f'<li><a href="./{B.esc(g["slug"])}/"><b>{B.esc(g["name"])}</b></a><small class="va"> {B.esc(alabel)} ・ {B.esc(when)}</small></li>')
    qans = (f"温泉地で、花火大会・祭り・桜まつりなどがある日に空いている宿を、イベントごとにまとめています(いま{len(gs)}件)。"
            + ("近いものは、" + "、".join(f"{B.jp_day(g['days'][0])}の{g['name']}({cfg['areas'][g['area']]['label']})" for g in gs[:3]) + "です。" if gs else ""))
    inner = (f'<div class="hero"><div class="crumb"><a href="../">{B.esc(site["name"])}</a> › イベントの日に泊まれる宿</div><h1>{B.esc(title)}</h1>'
             f'<p class="qans" id="qans">{B.esc(qans)}</p><p class="legend">{B.esc(EVENT_NOTE)}</p></div>'
             '<section class="card"><h2>これからのイベント(日付の順)</h2><ul>' + "".join(lis) + "</ul></section>")
    ld = [B.breadcrumb_ld([(site["name"], base + "/"), ("イベントの日に泊まれる宿", canonical)])]
    return B.shell(cfg, demo, "../", f"{title} | {site['name']}", qans[:150], canonical, inner, ld=ld)


def build(B, cfg, hotels, state, out_dir, now, demo, paths):
    """/event/ を作り直す。作ったページの数を返す(イベントがなければ 0 で、/event/ も消す)"""
    shutil.rmtree(out_dir / "event", ignore_errors=True)
    gs = groups(cfg, now.date())
    if not gs:
        return 0
    for g in gs:
        B.write_page(out_dir, f"event/{g['slug']}", render_event(B, cfg, g, hotels, state, now, demo))
        paths.append(f"event/{g['slug']}/")
    B.write_page(out_dir, "event", render_index(B, cfg, gs, now, demo))
    paths.append("event/")
    return len(gs) + 1
