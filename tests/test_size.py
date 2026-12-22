"""ページの重さの見張り。作ったページが上限を超えていたら失敗にする。
ページが重いと、ChatGPTなどのボットが読みに来る回数が減ることがあるため(他サイトの経験から)。
使い方: python3 tests/test_size.py [作ったページのフォルダ(省略すると public)]"""
import glob
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KB = 1024
# 種類ごとの上限(2026-12-22時点の最大より少し大きめ。これ以上重くしないための線)
LIMITS = [
    ("トップ", 400 * KB),
    ("温泉地のページ", 300 * KB),
    ("温泉地の日付ページ", 150 * KB),
    ("条件のページ", 800 * KB),
    ("宿のページ", 200 * KB),
]


def pages(out):
    areas = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["areas"]
    yield "トップ", out / "index.html"
    for a in areas:
        yield "温泉地のページ", out / a / "index.html"
        for f in glob.glob(str(out / a / "20*" / "index.html")):
            yield "温泉地の日付ページ", Path(f)
        for f in glob.glob(str(out / f"{a}-*" / "index.html")):
            yield "条件のページ", Path(f)
    for f in glob.glob(str(out / "hotel" / "*" / "index.html")):
        yield "宿のページ", Path(f)


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "public"
    lim = dict(LIMITS)
    worst, over = {}, []
    for kind, f in pages(out):
        if not f.exists():
            continue
        n = os.path.getsize(f)
        if n > worst.get(kind, (0, ""))[0]:
            worst[kind] = (n, str(f.relative_to(out)))
        if n > lim[kind]:
            over.append(f"{kind} {f.relative_to(out)}: {n // KB}KB(上限{lim[kind] // KB}KB)")
    for kind, _ in LIMITS:
        if kind in worst:
            print(f"{kind}: いちばん重いのは {worst[kind][1]} の {worst[kind][0] // KB}KB(上限{lim[kind] // KB}KB)")
    if over:
        print("FAIL 上限を超えたページがあります:")
        for x in over[:20]:
            print("  " + x)
        sys.exit(1)
    print("すべて成功")


if __name__ == "__main__":
    main()
