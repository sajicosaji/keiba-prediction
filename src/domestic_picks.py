"""
国内の「これを買う」を Discord へ短く送る係。
2026-11-01 追加(ユーザー「断定して買い目の指定して。穴でもいいから」)。
2026-12-20 作り直し(ユーザー「国内競馬があまりにもひどすぎる」「人気順とかの情報はいらない」):
  - 文面は 1行目=基準未満と遊び枠 / 2行目=レースと発走時刻 / 3行目〜=買い目と金額だけ。人気・根拠・見込みの数字は書かない
  - 重賞(G1・G2・G3。g1_auto.todays_g1 の一覧): 発走の30〜9分前に1回
      三連複 ◎1頭軸流し(合成オッズ5倍以上・合計 trio_yen 円) + ☆穴の単勝(今も10倍以上なら ana_yen 円)
      過去の点検(2023〜2025年)では三連複はどの帯も100%を超えず、1番人気軸の流しは約80%。
      11/1〜12/19 の実績は19レースで 29,000円→27,780円(回収96%)。数が少ないので確かな数字ではない
  - 重賞以外の全レース: 単勝 fuku_max 倍以下の馬がいれば、その馬の複勝を fuku_yen 円
      2023〜2025年の1,800レース(実際の払戻)で、単勝2.0倍以下の1番人気の複勝は 85%/88%/87%(的中約8割)。
      国内はどの買い方も回収100%に届かない(BOTの予想も市場を超えない)ので、負けにくく当たりやすい形にした
      判定は predict.py(check_and_send が発走8〜30分前に回す)が書いた data/pred_log のその時の単勝オッズで行う
  - 出した買い目は data/domestic/bets.csv に残し、domestic_settle.py が答え合わせをする
金額・倍率は data/domestic/config.json で変えられる
使い方: python src/domestic_picks.py [--race-id 202608050911 --force] [--dry] [--now 'YYYY-MM-DD HH:MM']
"""
import argparse
import csv
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SRC = Path(__file__).parent
sys.path.insert(0, str(SRC))
import g1_auto  # noqa: E402
import g1_post  # noqa: E402
import sanrenpuku  # noqa: E402

JST = ZoneInfo('Asia/Tokyo')
DATA = SRC.parent / 'data'
OUT = DATA / 'domestic'
SENT = OUT / 'sent.json'
BETS = OUT / 'bets.csv'
FAIL = OUT / 'send_fail.csv'
CONFIG = {'trio_yen': 1000, 'ana_yen': 500, 'fuku_yen': 500, 'fuku_max': 2.0}
WINDOW = (9, 30)  # 重賞: 発走の何分前から何分前まで。ループは13〜15分おき(重い日は17分)なので、21分の幅で必ず1回入る
LATE = 3          # 発走まで3分を切ったら出さない(買う時間がない)
VENUE = {'01': '札幌', '02': '函館', '03': '福島', '04': '新潟', '05': '東京',
         '06': '中山', '07': '中京', '08': '京都', '09': '阪神', '10': '小倉'}
# 2026-11-03 全部屋の決まり: 基準(回収100%以上)に届かない買い目は、1行目に「基準未満(検証では回収◯%)」と書く
HEAD_GRADE = '⚠ 基準未満(検証では回収約80%・11月からの実績96%)・国内は遊び枠'
HEAD_FLAT = '⚠ 基準未満(検証では回収87%)・国内は遊び枠'


def config():
    c = dict(CONFIG)
    f = OUT / 'config.json'
    if f.exists():
        c.update(json.loads(f.read_text(encoding='utf-8')))
    return c


def label(rid, post='', name=''):
    """中山11R ターコイズS 15:45"""
    s = f"{VENUE.get(rid[4:6], '')}{int(rid[10:12])}R" if len(rid) == 12 and rid[10:12].isdigit() else rid
    return ' '.join(x for x in (s, name, post) if x)


def g1_entry(rid):
    """g1_auto が昼に作った予想(印・☆・馬名)。無ければ None"""
    f = DATA / 'g1' / 'site.json'
    if not f.exists():
        return None
    return next((x for x in json.loads(f.read_text(encoding='utf-8')) if x['race_id'] == rid), None)


def make_grade(rid, grade, post_hm, cfg):
    win, _ = sanrenpuku.fetch(rid, '1')
    win = {int(k): v for k, v in win.items()}
    e = g1_entry(rid)
    title = (e or {}).get('header', [rid])[0].strip('【】') if e else ''
    trio, _ = sanrenpuku.run(rid, None, cfg['trio_yen'])
    lines_buy, bets = [], []
    if not trio.get('reason'):
        lines_buy += [f"三連複 {'-'.join(str(h) for h in p['combo'])} {p['yen']:,}円" for p in trio['points']]
        bets += [('三連複', '-'.join(str(h) for h in p['combo']), p['yen'], p['odds']) for p in trio['points']]
    ana = next((r for r in (e or {}).get('rows', []) if r.get('mark') == '☆'), None)
    if ana and win.get(int(ana['num']), 0) >= 10:
        n = int(ana['num'])
        lines_buy.append(f"単勝 {n}番 {ana['name']} {cfg['ana_yen']:,}円")
        bets.append(('単勝', str(n), cfg['ana_yen'], win[n]))
    name = title or (grade if grade else '')
    L = [HEAD_GRADE, f"🎯 **{label(rid, post_hm, name)}**"]
    if lines_buy:
        L += [f'👉 **{x}**' for x in lines_buy]
    else:
        L.append('👉 **今回は買わない**')
    return '\n'.join(L), bets, name or rid


def today_preds(now):
    """今日 predict.py が書いた pred_log → {race_id: [行…](最後に書いた回だけ)}"""
    f = DATA / 'pred_log' / f"{now.strftime('%Y-%m')}.csv"
    if not f.exists():
        return {}
    day, upto = now.strftime('%Y-%m-%d'), now.strftime('%Y-%m-%d %H:%M')
    by = {}
    with open(f, encoding='utf-8') as fh:
        for r in csv.DictReader(fh):
            if r['logged_at'].startswith(day) and r['logged_at'] <= upto:
                by.setdefault(r['race_id'], []).append(r)
    out = {}
    for rid, rows in by.items():
        t = max(r['logged_at'] for r in rows)
        out[rid] = [r for r in rows if r['logged_at'] == t]
    return out


def flat_pick(rows, cfg):
    """単勝 fuku_max 倍以下の馬(一番低いオッズの馬)がいれば、その馬の複勝。いなければ None"""
    cand = []
    for r in rows:
        try:
            cand.append((float(r['live_odds']), int(float(r['horse_num'])), r['horse_name']))
        except (ValueError, TypeError):
            continue
    if len(cand) < 5:  # 4頭以下は複勝が無いことがある / オッズが取れていない
        return None
    o, n, nm = min(cand)
    if o > cfg['fuku_max']:
        return None
    return {'kind': '複勝', 'num': n, 'name': nm, 'odds': o}


def record(now, rid, title, bets, sent):
    OUT.mkdir(parents=True, exist_ok=True)
    new = not BETS.exists()
    with open(BETS, 'a', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        if new:
            w.writerow(['noticed_at', 'race_id', 'race', 'kind', 'combo', 'yen', 'odds_at_notice'])
        for k, c, y, o in bets:
            w.writerow([now.strftime('%Y-%m-%d %H:%M'), rid, title, k, c, y, o])
    sent[rid] = now.strftime('%Y-%m-%d %H:%M')
    SENT.write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding='utf-8')


def flat_message(rid, post_hm, p, cfg):
    return '\n'.join([HEAD_FLAT, f"🎯 **{label(rid, post_hm)}**",
                      f"👉 **{p['kind']} {p['num']}番 {p['name']} {cfg['fuku_yen']:,}円**"])


def send(now, rid, msg):
    """届いた時だけ True。届かなければ記録しない(次の回、締切3分前まではもう一度送る)。
    届かなかったことは data/domestic/send_fail.csv に残す(GitHub に上がるので後から見られる)。"""
    wh = g1_post.get_webhook()
    ok = bool(wh) and g1_post.post(wh, msg)
    if not ok:
        print(f'{rid}: Discord に届かなかった' + ('' if wh else '(送り先がない)') + '。記録せず次の回にもう一度送る')
        OUT.mkdir(parents=True, exist_ok=True)
        new = not FAIL.exists()
        with open(FAIL, 'a', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            if new:
                w.writerow(['at', 'race_id', 'reason'])
            w.writerow([now.strftime('%Y-%m-%d %H:%M'), rid, 'send_failed' if wh else 'no_webhook'])
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--race-id')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--now', help='試験用: この時刻(YYYY-MM-DD HH:MM)として動かす。--dry と一緒に使う')
    ap.add_argument('--posts', help='試験用: 発走時刻の一覧(JSONファイル {race_id: "HH:MM"})。netkeiba を読まない')
    a = ap.parse_args()
    now = datetime.strptime(a.now, '%Y-%m-%d %H:%M').replace(tzinfo=JST) if a.now else datetime.now(JST)
    if a.now and not a.dry:
        print('--now は --dry と一緒にだけ使えます')
        return
    cfg = config()
    sent = json.loads(SENT.read_text(encoding='utf-8')) if SENT.exists() else {}

    # 1) 重賞
    if a.race_id:
        grades = [{'race_id': a.race_id, 'post': '', 'grade': '重賞'}]
    else:
        try:
            grades = g1_auto.todays_g1(now)
        except Exception as e:
            print(f'重賞の確認に失敗: {e}')
            grades = None
    for r in grades or []:
        rid = r['race_id']
        if rid in sent and not a.force:
            continue
        if r['post'] and not a.force:
            post = datetime.strptime(now.strftime('%Y-%m-%d ') + r['post'], '%Y-%m-%d %H:%M').replace(tzinfo=JST)
            if not (post - timedelta(minutes=WINDOW[1]) <= now <= post - timedelta(minutes=WINDOW[0])):
                continue
        msg, bets, title = make_grade(rid, r.get('grade', ''), r.get('post', ''), cfg)
        print(msg)
        if a.dry:
            continue
        if not send(now, rid, msg):
            continue
        record(now, rid, title, bets, sent)
    if a.race_id:
        return

    # 2) 重賞以外の全レース(predict.py が今日書いた予想の記録から)。重賞の一覧が読めない時は全部を平場の扱いにする
    grade_ids = {r['race_id'] for r in grades or []}
    preds = {rid: rows for rid, rows in today_preds(now).items() if rid not in grade_ids and rid not in sent}
    if not preds:
        return
    if a.posts:
        posts = json.loads(Path(a.posts).read_text(encoding='utf-8'))
    else:
        from scraper import get_today_races
        posts = {x['race_id']: x['start_time'] for x in get_today_races()}
    for rid in sorted(preds, key=lambda x: posts.get(x, '99:99')):
        post_hm = posts.get(rid, '')
        if not post_hm:
            print(f'{rid}: 発走時刻が分からないので出さない')
            continue
        post = datetime.strptime(now.strftime('%Y-%m-%d ') + post_hm.zfill(5), '%Y-%m-%d %H:%M').replace(tzinfo=JST)
        if now > post - timedelta(minutes=LATE):
            print(f'{rid}: 発走{post_hm}に間に合わないので出さない')
            if not a.dry:
                sent[rid] = 'late'
                SENT.write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding='utf-8')
            continue
        p = flat_pick(preds[rid], cfg)
        if not p:
            print(f'{label(rid, post_hm)}: 買わない(単勝{cfg["fuku_max"]}倍以下の馬なし)')
            if not a.dry:
                sent[rid] = 'pass'
                SENT.write_text(json.dumps(sent, ensure_ascii=False, indent=1), encoding='utf-8')
            continue
        msg = flat_message(rid, post_hm, p, cfg)
        print(msg)
        if a.dry:
            continue
        if not send(now, rid, msg):
            continue
        record(now, rid, label(rid), [('複勝', str(p['num']), cfg['fuku_yen'], p['odds'])], sent)


if __name__ == '__main__':
    main()
