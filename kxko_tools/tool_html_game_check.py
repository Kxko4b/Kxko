import re, pathlib

def _match_bracket(t, start, open_ch, close_ch):
    """Index just past the bracket matching t[start], skipping strings/comments; -1 if none."""
    depth = 0
    i = start
    n = len(t)
    while i < n:
        c = t[i]
        if c in ('"', "'", '`'):
            q = c
            i += 1
            while i < n:
                if t[i] == '\\':
                    i += 2
                    continue
                if t[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if c == '/' and i + 1 < n and t[i + 1] == '/':
            j = t.find('\n', i)
            i = n if j == -1 else j + 1
            continue
        if c == '/' and i + 1 < n and t[i + 1] == '*':
            j = t.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1

def main(arguments):
    p = pathlib.Path(arguments.get('path', 'index.html'))
    if not p.is_absolute():
        # workspace root is parent of kxko_tools; also try cwd
        candidates = [pathlib.Path.cwd() / p, pathlib.Path(__file__).resolve().parent.parent / 'workspace' / p, pathlib.Path(__file__).resolve().parent.parent / p]
        for c in candidates:
            if c.exists():
                p = c
                break
        else:
            p = candidates[0]
    if not p.exists():
        return {'ok': False, 'error': f'not found: {p}'}
    t = p.read_text(encoding='utf-8', errors='ignore')

    # --- GAMES array block: scope id extraction to the array only ---
    games_block = None
    m = re.search(r'\bGAMES\s*=\s*\[', t)
    if m:
        end = _match_bracket(t, m.end() - 1, '[', ']')
        if end != -1:
            games_block = t[m.end() - 1:end]
    scope = games_block if games_block is not None else t
    ids = [a or b for a, b in re.findall(r"""\bid\s*:\s*(?:'([^']+)'|"([^"]+)")""", scope)]

    play_fns = re.findall(r'function\s+(play\w+)\s*\(', t)
    defined = set(play_fns)

    # --- openGame body: scope dispatch references to the dispatcher only ---
    dispatch_scope = t
    og_found = False
    og = re.search(r'function\s+openGame\s*\(', t)
    if og:
        brace = t.find('{', og.end())
        if brace != -1:
            end = _match_bracket(t, brace, '{', '}')
            if end != -1:
                dispatch_scope = t[brace:end]
                og_found = True
    dispatched = set(re.findall(r'\b(play\w+)\b', dispatch_scope)) & defined
    undispatched = sorted(defined - dispatched)

    # --- per-game dispatch check: id string in dispatcher, or matching play fn dispatched ---
    missing = []
    for gid in ids:
        stem = re.sub(r'[^a-z0-9]', '', gid.lower())
        by_id = re.search(rf"['\"]{re.escape(gid)}['\"]", dispatch_scope) is not None
        by_fn = any(stem and (stem in fn.lower().replace('play', '', 1) or fn.lower().replace('play', '', 1) in stem) for fn in dispatched)
        if not by_id and not by_fn:
            missing.append(gid)

    title_m = re.search(r'<title>(.*?)</title>', t, re.S | re.I)
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    return {
        'ok': True,
        'path': str(p),
        'bytes': len(t.encode('utf-8', errors='ignore')),
        'title': title_m.group(1).strip() if title_m else None,
        'game_count': len(ids),
        'game_ids': ids,
        'games_block_found': games_block is not None,
        'openGame_found': og_found,
        'play_functions': sorted(defined),
        'play_function_count': len(defined),
        'dispatched_play_functions': sorted(dispatched),
        'undispatched_play_functions': undispatched,
        'games_without_dispatch': missing,
        'possibly_missing_dispatch': missing,
        'duplicate_ids': dupes,
        'script_open': t.lower().count('<script'),
        'script_close': t.lower().count('</script>'),
        'has_openGame': 'function openGame' in t,
        'has_stopAll': 'function stopAll' in t,
    }
