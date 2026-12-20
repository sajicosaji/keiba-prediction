"""
出す前の点検(2026-11-02)。本番と同じ Actions の環境で、各係を「送らない試し走り」で動かし、壊れていたら Discord に知らせる。
ユーザーの指摘「検証をしてから納品してくれ」を受けて作った。
過去の事故(10/25 pandas 3.1 で予想が全停止 / 10/25 三連複の書き間違い / 11/1 BCの出走馬0頭)を、本番の前に見つけるためのもの。
  - 全ファイルの文法(py_compile)
  - predict.py: 過去の決まったレース(血統なし)で ◎ が出るか
  - domestic_picks.py: 過去の決まったレースで買い目が出るか・文面に人気などの情報が混ざっていないか(重賞と平場)
  - domestic_settle.py: 結果ページから着順と払戻が読めるか(国内の答え合わせ)
  - g1_research / sanrenpuku: 決まった入力で計算が通るか(ネット不要)
  - overseas.py: 海外発売の一覧・日程が読めるか(daily --dry。通知はしない)
問題がなければ何も送らない。使い方: python tools/preflight.py [--no-discord]
"""
import py_compile
import subprocess
import sys
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SRC = BASE / 'src'
sys.path.insert(0, str(SRC))
PAST_RACE = '202608040911'  # 2026 菊花賞(確定オッズで試す)
results = []


def check(name, fn):
    only = __import__('os').environ.get('PREFLIGHT_ONLY', '')  # 手元で一部だけ試す時: PREFLIGHT_ONLY=国内,文法
    if only and not any(k in name for k in only.split(',')):
        return
    try:
        msg = fn()
        results.append((name, True, msg or ''))
    except Exception as e:  # 点検なので、何が起きても続ける
        results.append((name, False, f'{type(e).__name__}: {e}'))
        traceback.print_exc()


def run(args, need, timeout=600, bad=()):
    p = subprocess.run([sys.executable] + args, cwd=BASE, capture_output=True, text=True, timeout=timeout,
                       encoding='utf-8', errors='replace', env={**__import__('os').environ, 'PYTHONIOENCODING': 'utf-8'})
    out = p.stdout + p.stderr
    if 'Traceback' in out:
        raise RuntimeError(out[out.find('Traceback'):][-600:])
    hit = [x for x in bad if x in out]
    if hit:  # 例外で止まらずに印字だけする失敗(海外の取得失敗など)も拾う
        i = out.find(hit[0])
        raise RuntimeError(out[max(0, i - 200):i + 300])
    if not any(n in out for n in need):
        raise RuntimeError(f"出力に {' / '.join(need)} が無い: {out[-400:]}")
    return ''


def syntax():
    bad = []
    for f in sorted(SRC.glob('*.py')) + sorted((BASE / 'tools').glob('*.py')):
        try:
            py_compile.compile(str(f), doraise=True)
        except py_compile.PyCompileError as e:
            bad.append(f'{f.name}: {e.msg[:120]}')
    if bad:
        raise RuntimeError(' / '.join(bad))
    return f'{len(list(SRC.glob("*.py")))}ファイル'


def calc():
    import g1_research
    import sanrenpuku
    win = {1: 1.8, 2: 4.0, 3: 8.0, 4: 15.0, 5: 30.0, 6: 60.0}
    trio = {''.join(f'{x:02d}' for x in k): 20.0 for k in [(1, 2, 3), (1, 2, 4), (1, 3, 4), (1, 2, 5), (1, 3, 5)]}
    r = sanrenpuku.pick(win, trio, axis=None, budget=1000)
    assert r.get('points') and r['synth'] >= 5, r
    horses = [{'num': n, 'name': f'馬{n}', 'jockey': 'x', 'odds': o, 'p_mkt': 1 / o, 'p_model': 1 / o, 'runs': []} for n, o in win.items()]
    rows, _ = g1_research.build({'horses': horses, 'distance': '2000', 'surface': '芝'})
    assert rows[0]['mark'] == '◎'
    # 海外の発走時刻: JRAは深夜を「24時15分」と書く(2026-11-03 過去の愛チャンピオンSで判明。読めないと最終版が届かない)
    import overseas
    from datetime import datetime
    now = datetime(2026, 9, 10, tzinfo=overseas.JST)
    assert overseas.jst_time('9月13日（土曜）24時15分', now).strftime('%m-%d %H:%M') == '09-14 00:15'
    assert overseas.jst_time('10月4日（日曜）23時05分', now).strftime('%m-%d %H:%M') == '10-04 23:05'
    return ''


check('文法', syntax)
check('計算(三連複・G1の印・海外の発走時刻)', calc)
check('予想(predict.py)', lambda: run(['src/predict.py', PAST_RACE, '--no-pedigree'], ['◎']))
# 2026-12-20 ユーザー「人気順とかの情報はいらない」: 文面に人気・見込み・理由が混ざったら NG
NO_INFO = ('人気', '見込み', '理由', '勝率', 'EV', 'オッズは')
check('国内の言い切り配信(重賞)', lambda: run(['src/domestic_picks.py', '--race-id', PAST_RACE, '--dry'], ['👉'], bad=NO_INFO))


def flat():
    import domestic_picks as dp
    cfg = dict(dp.CONFIG)
    rows = [{'horse_num': str(n), 'horse_name': f'馬{n}', 'live_odds': str(o)} for n, o in ((3, 1.8), (5, 4.0), (1, 9.9), (7, 20), (2, 50))]
    p = dp.flat_pick(rows, cfg)
    assert p and p['num'] == 3 and p['kind'] == '複勝', p
    msg = dp.flat_message('202606050511', '15:45', p, cfg)
    assert msg.startswith('⚠ 基準未満(検証では回収') and '複勝 3番 馬3 500円' in msg and '中山11R 15:45' in msg, msg
    bad = [w for w in NO_INFO if w in msg]
    assert not bad, f'文面に {bad}'
    rows[0]['live_odds'] = '2.1'
    assert dp.flat_pick(rows, cfg) is None
    assert dp.flat_pick(rows[:4], cfg) is None  # 4頭以下は出さない
    return ''


check('国内の平場の複勝(判定と文面)', flat)


def settle_page():
    # 答え合わせは race.netkeiba の結果ページ(db.netkeiba が断られても読める所)。形が変わったら NG
    import domestic_settle as ds
    ranks, pay = ds.result_page(PAST_RACE)
    assert len(ranks) >= 10 and list(ranks.values()).count('1') == 1, ranks
    assert len(pay.get('fukusho', {})) == 3 and pay.get('sanfuku') and pay.get('tansho'), {k: len(v) for k, v in pay.items()}
    w = next(h for h, r in ranks.items() if r == '1')
    back, st = ds.settle_one({'combo': str(w), 'yen': '500', 'kind': '複勝'}, ranks, pay)
    assert st == '的中' and back == pay['fukusho'][w] * 5, (back, st)
    return f'複勝 {len(pay["fukusho"])}頭分'


check('国内の答え合わせ(結果ページ)', settle_page)
check('海外の見張り', lambda: run(['src/overseas.py', 'daily', '--dry'], [''], bad=('取得失敗', 'PMU失敗', 'JRA公式オッズ失敗', '読めず')))


def wide_pay():
    # ワイドの答え合わせは JRA 公式の結果ページの払戻を読む(2026-11-03)。形が変わると答え合わせが止まるので、決まったレースで確かめる。
    # 2026-12-15 JRA公式が「bot」を名乗る読み取りを断っている間は、予備(netkeiba)で答え合わせするので、ここでは JRA の可否だけ書く
    import overseas
    p = overseas.wide_payouts('/keiba/overseas/race/2026melbourne/')
    if not overseas.jra_ok():
        return f"JRA公式は読めない({overseas._jra['why']})→ 予備のnetkeibaで答え合わせ"
    assert p.get((11, 20)) == 1350 and len(p) == 3, p
    return ''


check('海外のワイドの払戻(結果ページ)', wide_pay)


def nk_backup():
    # 2026-12-15 JRA公式が読めない時の予備(netkeiba)。12/13 香港カップ(2026H1020108)の出馬表・JRAオッズ・結果が、決まった値で読めるか。
    # ここが壊れると、JRA公式に断られている間は海外が全部止まる(12/9〜12/15 の事故)
    import overseas
    c = overseas.nk_card('2026H1020108', '香港')
    assert c['name'].startswith('香港カップ') and c['post'] == '2026-12-13 17:55' and len(c['entries']) == 13, (c['name'], c['post'], len(c['entries']))
    assert sum(e['jpn'] for e in c['entries']) == 3, [e['trainer'] for e in c['entries']]
    o, _ = overseas.nk_win_odds('2026H1020108')
    assert len(o) == 13, o
    res = overseas.nk_result('2026H1020108')
    assert res['win_num'] == 11 and res['wide'].get((1, 11)) == 3930 and len(res['wide']) == 3, res
    # 2026-12-16 新しいレースの見つけ方: db.netkeiba の一覧 → (GitHubのサーバーからは読めない)番号当て。番号当ては毎回確かめる
    hit, ids = overseas.nk_meeting(2026, 'H1', 2)
    assert hit and {'2026H1020105', '2026H1020107', '2026H1020108'} <= set(ids), (hit, ids)
    try:
        lst = overseas.nk_list(overseas.datetime(2026, 12, 13, tzinfo=overseas.JST))
        assert '2026H1020108' in lst, lst
        how = '一覧OK'
    except Exception as e:
        how = f'一覧は使えない({str(e)[:50]})→ 番号当てで見つかる'
    return f'出馬表13頭・発走17:55・JRAオッズ13頭・ワイド払戻3組・{how}'


check('海外の予備の取り元(netkeiba)', nk_backup)


def ledger_page():
    # 帳簿(races.csv)に入れる db.netkeiba の結果ページが正しく読めるか(2026-11 に文字コードが EUC-JP→UTF-8 に変わり、
    # 11/15・16 の結果が文字化けした行で入って2週間止まった)。決まったレースの1着を帳簿と同じ値で確かめる
    import scraper
    rows = scraper.scrape_race_result(PAST_RACE, delay=0)
    if scraper.REFUSED['status']:
        # 2026-12-08 ごろから GitHub のサーバーの一部が db.netkeiba で 403 になる(サーバーの当たり外れで通る日もある)。
        # これはページの形が壊れたのではなく「今日は読ませてもらえない」なので NG にしない(12/12〜12/20 の点検が毎回これで落ちた)。
        # 断られ続けて帳簿が古くなった時は、本番の update_data が「断られています」と理由つきで警告を出す。
        # 読めた回(GitHub で通った日・手元の PC)では、下の1着の照合で形の変化を確かめる。断りをすり抜けることはしない
        return f"db.netkeibaに断られて確かめられない(HTTP {scraper.REFUSED['status']})→ 読める回に確かめる"
    w = [r for r in rows if r['finishing_pos'] == '1']
    assert len(rows) == 18 and w, f'{len(rows)}行しか読めない'
    got = (w[0]['race_date'], w[0]['horse_name'], w[0]['horse_num'], w[0]['odds'], w[0]['jockey'])
    assert got == ('20261025', 'ゴーイントゥスカイ', '9', '12.0', '武豊'), got
    return ''


check('結果の帳簿の取り込み(db.netkeiba)', ledger_page)


def hk_live():
    # 香港の歪みワイド(2026-11-30)。HKJC は決まった問い合わせ文しか受け付けないので、断られるようになったら本番の前に知らせる。
    # 開催の前後(オッズが出ている日)は、ワイド(QPL)の組が2頭ずつ読めるかと、計算が通るかも確かめる
    import overseas
    ents = [{'num': n, 'jpn': n == 1} for n in range(1, 5)]
    _, p = overseas.dist_calc(ents, {'QPL': {(2, 3): 5.0, (1, 2): 2.0}}, {'5': {'0203': 9.0, '0102': 9.0}})
    assert [x['c'] for x in p] == [[2, 3]], p
    o, at = overseas.hk_odds(1, ('WIN', 'QPL'))
    q = o.get('QPL') or {}
    assert all(len(c) == 2 for c in q), list(q)[:3]
    # 2026-12-15 HKJC は「今の開催」しか返さないので、開催日(売り場の番号の中)が読めないと別の開催を使いかねない
    if q and not at.get('_meeting'):
        raise RuntimeError('HKJCの開催日が読めない(売り場の番号の形が変わった)')
    assert all(len(c) == 1 for c in o.get('WIN') or {}), list(o.get('WIN'))[:3]
    if q and not overseas.hk_hm(at.get('QPL')):
        raise RuntimeError(f"HKJCの更新時刻が読めない: {at.get('QPL')}")
    return f"香港1R ワイド{len(q)}組(開催日 {at.get('_meeting')})" if q else '開催前(オッズなし)'


check('香港のオッズ(HKJC)', hk_live)

ng = [r for r in results if not r[1]]
for name, ok, msg in results:
    print(('OK ' if ok else 'NG ') + name + (f' … {msg}' if msg else ''))
if ng and '--no-discord' not in sys.argv:
    import g1_post
    wh = g1_post.get_webhook()
    if wh:
        g1_post.post(wh, '🛠 **競馬BOTの点検で不具合が見つかりました**(本番の前に直します)\n' +
                     '\n'.join(f'・{n}: {m[:300]}' for n, _, m in ng))
sys.exit(1 if ng else 0)
