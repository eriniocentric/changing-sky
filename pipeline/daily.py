"""Daily job for Changing Sky: capture the newest Rubin night from Fink as a raw table, then (with --site) build its tiles.

Why it must run every day: Fink's cone search returns each object's LATEST alert. For the newest night
that is the night's own alert, so one sweep captures the night exactly. Once a later night has been
ingested, objects seen again show the later alert instead, and the night can only be rebuilt with a much
slower light-curve pass. Nights that were missed are therefore listed in missing.json, not fetched here.

A night is captured only once Fink's statistics list it; before that the telescope may still be observing.
If the capture holds fewer than COMPLETE of the objects Fink counts, it is captured again on later runs while
it is still the newest night (at most MAX_TRIES captures in all), and the fuller capture is kept.

Usage: python pipeline/daily.py --raw <folder for raw tables> [--site <site-data folder>] [--keep-raw N] [--night YYYYMMDD]
Only the newest N raw nights are kept (default 7); published nights are listed in <site>/data/nights.json.
"""
import argparse, datetime as dt, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fink_night as fn

FIRST_NIGHT = '20261115'      # first night captured by this pipeline
COMPLETE = 0.98               # complete captures reach 0.995 or more of Fink's object count
MAX_TRIES = 4                 # captures per night, so a night that stays short does not cost a sweep on every run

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

def raw_stats(raw, night):
    p = os.path.join(raw, f'raw_{night}.stats.json')
    return json.load(open(p)) if os.path.exists(p) else {}

def is_short(st, fink_row):
    """True if a stored capture (its stats) misses too many of the objects Fink counts for the night now."""
    total = int((fink_row or {}).get('f:objects', 0) or 0)
    return bool(total) and bool(st) and st.get('objects', 0) < COMPLETE * total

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
    newest = max(stats) if stats else None
    night = a.night or (newest if newest and newest >= FIRST_NIGHT else None)
    log = lambda *x: print(*x, flush=True)
    log('Fink nights known:', len(stats), '| newest in statistics:', newest, '| already captured:', sorted(have)[-3:])
    old = raw_stats(a.raw, night) if night else {}
    again = is_short(old, stats.get(night)) and old.get('tries', 1) < MAX_TRIES
    if night is None:
        log('Fink lists no night to capture; nothing captured')
    elif night in have and not again:
        log(night, 'already captured')
        if is_short(old, stats.get(night)):
            log(night, ': still short after', old.get('tries', 1), 'captures; keeping', old['objects'], 'objects')
    else:
        newer = [n for n in stats if n > night]
        if newer:
            log(night, 'is no longer the newest night (newer:', newer, '), so the fast capture would be wrong')
        else:
            if again:
                log(night, ': only', old['objects'], 'of', stats[night]['f:objects'], 'objects so far; capturing again')
            try:
                df, st = fn.collect_night(night, log=log)
            except Exception as ex:
                if not again: raise
                log(night, ': repeat capture failed, keeping the earlier one:', repr(ex)); df, st = None, dict(objects=0, objects_with_later_alert=0)
            fs = stats.get(night) or {}
            st['fink_objects'] = int(fs.get('f:objects', 0) or 0); st['fink_alerts'] = int(fs.get('f:alerts', 0) or 0)
            st['fink_sso'] = int(fs.get('f:is_sso', 0) or 0); st['fink_visits'] = int(fs.get('f:visits', 0) or 0)
            st['coverage_vs_fink_objects'] = round(st['objects'] / st['fink_objects'], 4) if st['fink_objects'] else None
            st['captured_utc'] = utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')
            st['tries'] = old.get('tries', 1) + 1 if again else 1
            log(json.dumps(st))
            if st['objects_with_later_alert'] > 0.02 * st['objects'] or st['objects'] <= (old.get('objects', 0) if again else 0):
                log(night, ': nothing saved (no alerts, a later night already mixed in, or no fuller than the earlier capture)')
                if again:
                    old['tries'] = st['tries']; json.dump(old, open(os.path.join(a.raw, f'raw_{night}.stats.json'), 'w'))
            else:
                df[df['in_night']].drop(columns=['in_night']).to_parquet(os.path.join(a.raw, f'raw_{night}.parquet'))
                json.dump(st, open(os.path.join(a.raw, f'raw_{night}.stats.json'), 'w'))
                for f in (f'xm_{night}.parquet', f'xm_{night}.stats.json'):   # cross-matches of the earlier, shorter capture
                    if os.path.exists(os.path.join(a.raw, f)): os.remove(os.path.join(a.raw, f))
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
    if not stats: return            # Fink's statistics did not answer: leave missing.json as it was
    missing = sorted(n for n in stats if n >= FIRST_NIGHT and n not in have)
    json.dump({'missing_nights': missing, 'checked_utc': utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')}, open(os.path.join(a.raw, 'missing.json'), 'w'))
    log('nights in Fink since', FIRST_NIGHT, 'not captured:', missing)

if __name__ == '__main__':
    main()
