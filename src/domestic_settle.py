"""
国内の「これを買う」(data/domestic/bets.csv)の答え合わせ係。2026-12-20 追加。
  - 結果ページ(race.netkeiba の結果・払戻。db.netkeiba は使わない)で精算し、data/domestic/results.csv に1点ずつ書く
  - 取消・除外の馬を含む買い目は返還(賭けた分が戻る)。競走中止は外れ
  - --summary: その日の買い目が全部精算できたら、Discord に1日1回だけ答え合わせを送る(送った日は summary_sent.json)
day_runner の最後と keiba.yml の毎晩の便から呼ばれる。精算済みの点は二度と読みに行かない。
使い方: python src/domestic_settle.py [--summary] [--dry]
"""
import argparse
import csv
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SRC = Path(__file__).parent
sys.path.insert(0, str(SRC))
from scraper import _get  # noqa: E402

JST = ZoneInfo('Asia/Tokyo')
OUT = SRC.parent / 'data' / 'domestic'
BETS = OUT / 'bets.csv'
RESULTS = OUT / 'results.csv'
SENT = OUT / 'summary_sent.json'
FIELDS = ['date', 'race_id', 'race', 'kind', 'combo', 'yen', 'payout', 'status', 'settled_at']
KEY = {'単勝': 'tansho', '複勝': 'fukusho', 'ワイド': 'wide', '馬連': 'umaren', '三連複': 'sanfuku'}
LABEL = {'単勝': 'tansho', '複勝': 'fukusho', 'ワイド': 'wide', '馬連': 'umaren', '3連複': 'sanfuku', '三連複': 'sanfuku'}


def read(path):
    if not path.exists():
        return []
    with open(path, encoding='utf-8') as f:
        return list(csv.DictReader(f))


def result_page(rid):
    """結果ページ → ({馬番: 着順の文字}, {券種: {組: 円}})。まだ結果が無ければ ({}, {})"""
    res = _get(f'https://race.netkeiba.com/race/result.html?race_id={rid}', encoding='UTF-8')
    t = res.text
    ranks = {}
    # 着順の表(All_Result_Table)の中だけを読む。ページには HorseList の行を持つ別の表もあり、
    # それを読むと1着の馬の着順が空で上書きされる(2026-12-20 点検で菊花賞の結果ページで判明)
    i = t.find('All_Result_Table')
    body = t[i:t.find('</table>', i)] if i >= 0 else ''
    for row in re.findall(r'<tr[^>]*HorseList[^>]*>(.*?)</tr>', body, re.S):
        tds = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        if len(tds) < 3:
            continue
        txt = [re.sub(r'\s+', '', re.sub(r'<[^>]+>', '', x)) for x in tds[:3]]
        if txt[2].isdigit():
            ranks[int(txt[2])] = txt[0]
    pay = {}
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', t, re.S):
        th = re.search(r'<th[^>]*>(.*?)</th>', tr, re.S)
        if not th:
            continue
        lab = re.sub(r'<[^>]+>|\s', '', th.group(1))
        key = LABEL.get(lab)
        if not key:
            continue
        tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)
        if len(tds) < 2:
            continue
        nums = [int(x) for x in re.findall(r'\d+', re.sub(r'<[^>]+>', ' ', tds[0]))]
        yens = [int(x.replace(',', '')) for x in re.findall(r'([\d,]+)円', re.sub(r'<[^>]+>', ' ', tds[1]))]
        if not yens or not nums or len(nums) % len(yens):
            continue
        k = len(nums) // len(yens)
        pay[key] = {(nums[i * k] if k == 1 else frozenset(nums[i * k:(i + 1) * k])): y for i, y in enumerate(yens)}
    if not ranks or 'tansho' not in pay:
        return {}, {}
    return ranks, pay


def settle_one(b, ranks, pay):
    nums = [int(x) for x in b['combo'].split('-')]
    yen = int(b['yen'])
    if any(ranks.get(n, '') in ('取消', '除外') for n in nums):
        return yen, '返還'
    tb = pay.get(KEY.get(b['kind'], ''), {})
    y = tb.get(nums[0] if len(nums) == 1 else frozenset(nums), 0)
    back = yen * y // 100
    return back, ('的中' if back > 0 else '外れ')


def settle(now, dry=False):
    bets = read(BETS)
    done = {(r['race_id'], r['kind'], r['combo']) for r in read(RESULTS)}
    todo = {}
    for b in bets:
        if (b['race_id'], b['kind'], b['combo']) not in done:
            todo.setdefault(b['race_id'], []).append(b)
    new = []
    for rid, bs in todo.items():
        try:
            ranks, pay = result_page(rid)
        except Exception as e:
            print(f'{rid} 結果ページを読めず: {e}')
            continue
        time.sleep(3)
        if not ranks:
            print(f'{rid} まだ結果なし')
            continue
        for b in bs:
            back, st = settle_one(b, ranks, pay)
            new.append({'date': b['noticed_at'][:10], 'race_id': rid, 'race': b['race'], 'kind': b['kind'],
                        'combo': b['combo'], 'yen': b['yen'], 'payout': back, 'status': st,
                        'settled_at': now.strftime('%Y-%m-%d %H:%M')})
            print(f"{b['race']} {b['kind']} {b['combo']} {b['yen']}円 → {st} {back:,}円")
    if new and not dry:
        first = not RESULTS.exists()
        with open(RESULTS, 'a', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            if first:
                w.writeheader()
            w.writerows(new)
    return new


def summary_text(day, rows, all_rows, since):
    st = sum(int(r['yen']) for r in rows)
    bk = sum(int(r['payout']) for r in rows)
    hit = sum(r['status'] == '的中' for r in rows)
    ast = sum(int(r['yen']) for r in all_rows)
    abk = sum(int(r['payout']) for r in all_rows)
    m, d = int(day[5:7]), int(day[8:10])
    L = [f"📒 国内の答え合わせ {m}/{d}: {len(rows)}点・的中{hit}点 / {st:,}円 → {bk:,}円(回収{bk / st * 100:.0f}%)"]
    if ast:
        L.append(f"{int(since[5:7])}/{int(since[8:10])}からの合計: {ast:,}円 → {abk:,}円(回収{abk / ast * 100:.0f}%)")
    return '\n'.join(L)


def summary(now, dry=False):
    """買い目が全部精算できた日のうち、まだ送っていない日の答え合わせを送る"""
    sent = json.loads(SENT.read_text(encoding='utf-8')) if SENT.exists() else {}
    bets, res = read(BETS), read(RESULTS)
    keys = {(r['race_id'], r['kind'], r['combo']) for r in res}
    days = sorted({b['noticed_at'][:10] for b in bets})
    since = min((r['date'] for r in res if r['date'] >= '2026-12-20'), default='')
    msgs = []
    for day in days:
        if day in sent or day < '2026-12-20':  # 新しい買い方(12/20〜)だけを数える
            continue
        todays = [b for b in bets if b['noticed_at'][:10] == day]
        if any((b['race_id'], b['kind'], b['combo']) not in keys for b in todays):
            print(f'{day} はまだ精算しきれていない')
            continue
        rows = [r for r in res if r['date'] == day]
        allr = [r for r in res if '2026-12-20' <= r['date'] <= day]
        msgs.append((day, summary_text(day, rows, allr, since)))
    for day, msg in msgs:
        print(msg)
        if dry:
            continue
        import g1_post
        wh = g1_post.get_webhook()
        if not (wh and g1_post.post(wh, msg)):
            print(f'{day} の答え合わせは Discord に届かなかった。次の回にもう一度送る')
            continue
        sent[day] = now.strftime('%Y-%m-%d %H:%M')
        SENT.write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding='utf-8')
    return msgs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--summary', action='store_true')
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args()
    now = datetime.now(JST)
    settle(now, a.dry)
    if a.summary:
        summary(now, a.dry)


if __name__ == '__main__':
    main()
