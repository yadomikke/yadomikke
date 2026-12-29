"""「今週末」「来週末」「次の連休」「年末年始」「クリスマス」の日付を計算する。

update.py(取得する日付を増やす)と build.py(日付別ページを作る)の両方から使います。
ここで言う日付は、すべて「チェックイン日」です。
"""
from datetime import date, timedelta

WD = "月火水木金土日"


def md(d):
    return f"{d.month}/{d.day}"


def dlabel(d, holidays=()):
    mark = "祝" if d.isoformat() in holidays else ""
    return f"{md(d)}({WD[d.weekday()]}{mark})"


def holiday_blocks(days, holidays):
    """連続する休み(土日祝)が3日以上のかたまりを (最初の日, 最後の日) で返す"""
    off = [(d.weekday() >= 5) or (d.isoformat() in holidays) for d in days]
    blocks, i = [], 0
    while i < len(days):
        if off[i]:
            j = i
            while j + 1 < len(days) and off[j + 1]:
                j += 1
            if j - i + 1 >= 3:
                blocks.append((days[i], days[j]))
            i = j + 1
        else:
            i += 1
    return blocks


def _nth_monday(y, m, n):
    d = date(y, m, 1)
    d += timedelta(days=(7 - d.weekday()) % 7)
    return d + timedelta(days=7 * (n - 1))


def holiday_name(a, b):
    """連休(a〜b)に含まれる主な祝日の名前(「成人の日」など)。見つからなければ空"""
    names = []
    d = a
    while d <= b:
        y, m = d.year, d.month
        if d == _nth_monday(y, 1, 2):
            names.append("成人の日")
        elif (m, d.day) == (2, 11):
            names.append("建国記念の日")
        elif (m, d.day) == (2, 23):
            names.append("天皇誕生日")
        elif m == 3 and d.day in (20, 21):
            names.append("春分の日")
        elif (m, d.day) in ((4, 29), (5, 3), (5, 4), (5, 5)):
            names.append("ゴールデンウィーク")
        elif d == _nth_monday(y, 7, 3):
            names.append("海の日")
        elif (m, d.day) == (8, 11):
            names.append("山の日")
        elif d == _nth_monday(y, 9, 3):
            names.append("敬老の日")
        elif d == _nth_monday(y, 10, 2):
            names.append("スポーツの日")
        elif (m, d.day) == (11, 3):
            names.append("文化の日")
        elif (m, d.day) == (11, 23):
            names.append("勤労感謝の日")
        elif (m, d.day) == (1, 1):
            names.append("お正月")
        d += timedelta(days=1)
    return "・".join(dict.fromkeys(names))


def _span(ds, holidays):
    if not ds:
        return ""
    if len(ds) == 1:
        return dlabel(ds[0], holidays)
    return f"{dlabel(ds[0], holidays)}〜{dlabel(ds[-1], holidays)}"


def _weekend(today, add_weeks):
    # 「次の土曜」を軸に、前日の金曜(まだ過ぎていなければ)も含める
    sat = today + timedelta(days=(5 - today.weekday()) % 7) + timedelta(days=7 * add_weeks)
    fri = sat - timedelta(days=1)
    return [d for d in (fri, sat) if d >= today]


def all_scenes(cfg, today):
    """日付別ページの定義を順番に返す。dates が空なら「今年の分は終了」のページになる。"""
    holidays = set(cfg.get("holidays", []))
    horizon = int(cfg.get("search", {}).get("scene_days_ahead", 150))
    scenes = []

    def add(slug, name, ds, note):
        scenes.append({"slug": slug, "name": name, "dates": ds, "span": _span(ds, holidays), "note": note})

    add("shumatsu", "今週末", _weekend(today, 0), "金曜泊と土曜泊(チェックイン日)の空室です。")
    if today.weekday() in (6, 0, 1, 2):
        # 日曜〜水曜は、次の週末を「来週末」と呼ぶ人も多い。見出しに両方を書く(AIへの質問の言葉と合わせるため)
        # (12/9(水)の確認で、ChatGPTは「来週末」を今週末の12/12と読んで探していた)
        scenes[-1]["label"] = "今週末・来週末"
    add("raishu", "来週末", _weekend(today, 1), "金曜泊と土曜泊(チェックイン日)の空室です。")

    # 次の連休(土日祝で3日以上続くもの)。前日の夜から、最終日の前日まで
    days = [today + timedelta(days=i) for i in range(horizon + 8)]
    blocks = [(a, b) for a, b in holiday_blocks(days, holidays) if b > today]
    for i_, (slug, name) in enumerate((("renkyu", "次の連休"), ("renkyu2", "その次の連休"))):
        ds, blk = [], None
        if i_ < len(blocks):
            a, b = blocks[i_]
            ds = [d for d in [a - timedelta(days=1)] + [a + timedelta(days=i) for i in range((b - a).days)] if d >= today]
            blk = (a, b)
        add(slug, name, ds,
            ("土日祝が3日以上続く、直近の連休" if i_ == 0 else "直近の連休の次の連休(成人の日の3連休など)")
            + "の空室です(前日の夜から、最終日の前日泊まで)。祝日は設定ファイルの一覧にもとづきます。")
        if blk and ds:
            # 人は連休を「休みの日」で数える(例: 11/21〜11/23の3連休)。ここでの日付は泊まる日(前夜〜最終日の前日)なので、両方を書く
            hn = holiday_name(*blk)
            # 名前のある連休は、名前を先に書く(AIは「成人の日の3連休」の言葉で探すため)。例: 成人の日の3連休(1月9日〜1月11日)
            _nd = (blk[1] - blk[0]).days + 1
            scenes[-1]["label"] = (f"{hn}の{_nd}連休({blk[0].month}月{blk[0].day}日〜{blk[1].month}月{blk[1].day}日)" if hn
                                   else f"{md(blk[0])}〜{md(blk[1])}の{_nd}連休")
            scenes[-1]["span"] = f"泊まる日 {dlabel(ds[0], holidays)}〜{dlabel(ds[-1], holidays)}"

    y = today.year if not (today.month == 1 and today.day <= 3) else today.year - 1
    # 冬休みが始まる12/26から、1/3の夜まで(チェックアウトは1/4まで)。12/26・27を含めないと、クリスマスとの間にすき間ができる
    ds = [d for d in (date(y, 12, 26) + timedelta(days=i) for i in range(9)) if d >= today]
    add("nenmatsu", "年末年始", ds, "12/26〜1/3にチェックインする場合の空室です(大晦日・お正月を含む)。")
    if ds:
        # 「大晦日」「お正月」で聞く人も多いので、見出しに言い換えを入れる
        scenes[-1]["label"] = "年末年始(大晦日・お正月)"

    y = today.year if today <= date(today.year, 12, 25) else today.year + 1
    ds = [d for d in (date(y, 12, 23), date(y, 12, 24), date(y, 12, 25)) if d >= today]
    add("xmas", "クリスマス", ds, "12/23〜12/25にチェックインする場合の空室です。")
    return scenes


def area_days(cfg, area_key):
    """そのエリアで、何日先まで取得するか(エリアごとの指定があればそれを優先)"""
    a = cfg.get("areas", {}).get(area_key, {})
    return int(a.get("days_ahead") or cfg.get("search", {}).get("days_ahead", 31))


REST_EVE_AHEAD = 70   # 土曜日・祝日の前日(次の日が休みの夜)は、何日先まで空室を取って日付ページにするか(12/22のChatGPTテストで2月の週末に答えられず負けたため、42日から延長)


def is_rest_eve(d, holidays):
    """次の日が休みになる夜(土曜日・祝日の前日)。温泉宿が混み、日付で聞かれやすい日"""
    return d.weekday() == 5 or (d + timedelta(days=1)).isoformat() in set(holidays)


def key_nights(cfg, today):
    """空きの減り方を毎日記録する夜: 6週間先までの土曜日・祝日の前日と、クリスマス・年末年始・連休の日(2か月先まで)"""
    hol = cfg.get("holidays", [])
    out = {today + timedelta(days=o) for o in range(0, REST_EVE_AHEAD + 1) if is_rest_eve(today + timedelta(days=o), hol)}
    for sc in all_scenes(cfg, today):
        if sc["slug"] in ("xmas", "nenmatsu", "renkyu", "renkyu2"):
            out |= {d for d in sc["dates"] if 0 <= (d - today).days <= 60}
    return sorted(out)


def extra_dates(cfg, today, area_key=None):
    """通常の取得範囲(days_ahead)の外にある、日付別ページ用の日付(年末年始などの日程と、6週間先までの土曜日・祝日の前日)"""
    s = cfg.get("search", {})
    main_n = area_days(cfg, area_key) if area_key else int(s.get("days_ahead", 31))
    horizon = int(s.get("scene_days_ahead", 150))
    out = set()
    for sc in all_scenes(cfg, today):
        for d in sc["dates"]:
            off = (d - today).days
            if main_n <= off <= horizon:
                out.add(d)
    hol = cfg.get("holidays", [])
    out |= {today + timedelta(days=o) for o in range(main_n, min(REST_EVE_AHEAD, horizon) + 1)
            if is_rest_eve(today + timedelta(days=o), hol) or (today + timedelta(days=o)).isoformat() in set(hol)}
    # ↑祝日の夜も取る(12/24のChatGPTテストで「2/11(祝) 伊豆高原」に答えるページがなかったため。年に十数日だけ)
    if area_key:
        out |= {d for d in event_fetch_days(cfg, area_key, today) if main_n <= (d - today).days <= horizon}   # 花火大会・祭りなどの日
    return sorted(out)


# ---- 温泉地のイベント(花火大会・祭り・桜まつりなど。data/events.json の area のある行) ----------
# 1行 = {"area": 温泉地のキー, "date": 開始日, "to": 終了日(1日だけなら省略), "name": イベント名, "source": 出典のURL, "slug": 省略可}
# update.py と build.py が起動時に load_area_events() を呼び、cfg["_area_events"] に入れる(config.json には書き戻さない)
EVENT_PERIOD_ALL = 4   # この日数以下の催し(2日間の祭りなど)は、全部の日を取る。長い期間(桜まつりなど)は、初日と、休みの前の夜だけ取る


def load_area_events(cfg, data_dir):
    import hashlib
    import json
    from pathlib import Path
    try:
        raw = json.loads((Path(data_dir) / "events.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    out = []
    for e in (raw or {}).get("events", []):
        area, name = e.get("area"), " ".join(str(e.get("name") or "").split())[:60]
        if area not in cfg.get("areas", {}) or not name:
            continue
        try:
            d1 = date.fromisoformat(str(e.get("date", "")))
            d2 = date.fromisoformat(str(e.get("to") or e.get("date")))
        except ValueError:
            continue
        if d2 < d1 or (d2 - d1).days > 92:
            continue
        slug = str(e.get("slug") or "") or f"{area}-" + hashlib.md5(name.encode("utf-8")).hexdigest()[:6]
        out.append({"area": area, "name": name, "from": d1, "to": d2, "slug": slug, "source": str(e.get("source") or "")})
    cfg["_area_events"] = out
    return out


def event_days(ev):
    return [ev["from"] + timedelta(days=i) for i in range((ev["to"] - ev["from"]).days + 1)]


def area_event_map(cfg, area, today, horizon=None):
    """{日付: [イベント, …]}: その温泉地で、今日から horizon 日先までにイベントがある日"""
    horizon = int(horizon or cfg.get("search", {}).get("scene_days_ahead", 150))
    out = {}
    for ev in cfg.get("_area_events", []):
        if ev["area"] != area:
            continue
        for d in event_days(ev):
            if 0 <= (d - today).days <= horizon:
                out.setdefault(d, []).append(ev)
    return out


def event_fetch_days(cfg, area, today):
    """空室を取るイベントの日: 短い催しは全部の日、長い期間の催しは初日と休みの前の夜"""
    hol = cfg.get("holidays", [])
    out = set()
    for d, evs in area_event_map(cfg, area, today).items():
        if any((ev["to"] - ev["from"]).days + 1 <= EVENT_PERIOD_ALL or d == ev["from"] for ev in evs) or is_rest_eve(d, hol):
            out.add(d)
    return out
