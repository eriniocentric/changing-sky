"""Daily job for Changing Sky: capture the newest Rubin night from Fink as a raw table, then (with --site) build its tiles.

Why it must run every day: Fink's cone search returns each object's LATEST alert. For the newest night
that is the night's own alert, so one sweep captures the night exactly. Once a later night has been
ingested, objects seen again show the later alert instead, and the night can only be rebuilt with a much
slower light-curve pass. Nights that were missed are therefore listed in missing.json, not fetched here.

Usage: python pipeline/daily.py --raw <folder for raw tables> [--site <site-data folder>] [--keep-raw N] [--night YYYYMMDD]
Only the newest N raw nights are kept (default 7); published nights are listed in <site>/data/nights.json.
"""
import argparse, datetime as dt, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fink_night as fn

FIRST_NIGHT = '20261115'      # first night captured by this pipeline

def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)

def fink_nights():
    out = {}
    for month in sorted({utcnow().strftime('%Y%m'), (utcnow() - dt.timedelta(days=20)).strftime('%Y%m')}):
        try:
            for r in fn._post('statistics', {'date': month, 'output-format': 'json'}, tries=2).json():
                out[str(r['f:night'])] = r
        except Exception as ex:
            print('statistics failed for', month, ex, flush=True)
    return out

def prune_raw(raw, keep, log=print):
    """Keep only the newest `keep` nights of raw and cross-match tables (the raw branch is not an archive; Fink is)."""
    nights = sorted({f.split('_')[1][:8] for f in os.listdir(raw) if f.startswith(('raw_', 'xm_')) and f[-8:] in ('.parquet', 'ats.json')})
    for n in nights[:-keep] if keep > 0 else []:
        for f in os.listdir(raw):
            if f.startswith((f'raw_{n}', f'xm_{n}')):
                os.remove(os.path.join(raw, f))
        log('removed raw tables for', n, '(older than the newest', keep, 'nights)')

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--raw', required=True); ap.add_argument('--site'); ap.add_argument('--night'); ap.add_argument('--keep-raw', type=int, default=7)
    a = ap.parse_args(); os.makedirs(a.raw, exist_ok=True)
    have = {f[4:12] for f in os.listdir(a.raw) if f.startswith('raw_') and f.endswith('.parquet')}
    built = set()
    if a.site and os.path.exists(os.path.join(a.site, 'data', 'nights.json')):
        built = {n['night'] for n in json.load(open(os.path.join(a.site, 'data', 'nights.json'))).get('nights', [])}
    # Captured but never built (an earlier build failed): these are retried below, not treated as done.
    unbuilt = sorted(n for n in have if a.site and n > max(built, default=''))
    have |= built
    stats = fink_nights()
    today = utcnow().strftime('%Y%m%d')
    newest = max(stats) if stats else None
    # Prefer the newest night Fink lists that is not stored yet (it may have been ingested after yesterday's runs);
    # otherwise try today's date, which Fink's statistics may not list yet.
    night = a.night or (newest if newest and newest not in have and newest >= FIRST_NIGHT else today)
    log = lambda *x: print(*x, flush=True)
    log('Fink nights known:', len(stats), '| newest in statistics:', max(stats) if stats else None, '| already captured:', sorted(have)[-3:])
    if night in have:
        log(night, 'already captured')
    else:
        newer = [n for n in stats if n > night]
        if newer:
            log(night, 'is no longer the newest night (newer:', newer, '), so the fast capture would be wrong; listing it as missing')
        else:
            df, st = fn.collect_night(night, log=log)
            fs = stats.get(night) or fn.fink_night_stats(night) or {}
            st['fink_objects'] = int(fs.get('f:objects', 0) or 0); st['fink_alerts'] = int(fs.get('f:alerts', 0) or 0)
            st['fink_sso'] = int(fs.get('f:is_sso', 0) or 0); st['fink_visits'] = int(fs.get('f:visits', 0) or 0)
            st['coverage_vs_fink_objects'] = round(st['objects'] / st['fink_objects'], 4) if st['fink_objects'] else None
            st['captured_utc'] = utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')
            log(json.dumps(st))
            if st['objects'] == 0:
                log(night, ': no alerts found (no observing, or data not in Fink yet); nothing saved')
            elif st['objects_with_later_alert'] > 0.02 * st['objects']:
                log(night, ': a later night is already mixed in; not saved as a clean night')
            else:
                df[df['in_night']].drop(columns=['in_night']).to_parquet(os.path.join(a.raw, f'raw_{night}.parquet'))
                json.dump(st, open(os.path.join(a.raw, f'raw_{night}.stats.json'), 'w'))
                have.add(night); log('saved', night, st['objects'], 'objects')
                unbuilt.append(night)
    if a.site and unbuilt:
        import build_night
        night = max(unbuilt)
        try:
            e = build_night.build(night, a.raw, a.site, log=log)
            log('built', night, e['n'], 'alerts in', e['tiles'], 'tiles; cross-match complete:', e['xm'])
        except Exception as ex:
            log('BUILD FAILED for', night, ':', repr(ex))
            raise
    prune_raw(a.raw, a.keep_raw, log)
    missing = sorted(n for n in stats if n >= FIRST_NIGHT and n not in have and n != today)
    json.dump({'missing_nights': missing, 'checked_utc': utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')}, open(os.path.join(a.raw, 'missing.json'), 'w'))
    log('nights in Fink since', FIRST_NIGHT, 'not captured:', missing)

if __name__ == '__main__':
    main()
