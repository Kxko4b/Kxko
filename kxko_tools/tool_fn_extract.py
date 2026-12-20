def main(arguments):
    import re, os
    path = arguments.get('path', 'index.html')
    fn = arguments.get('fn', '')
    here = os.path.dirname(os.path.abspath(globals().get('__file__', os.getcwd())))
    candidates = [path, os.path.join(os.getcwd(), 'workspace', path), os.path.join(here, '..', 'workspace', path), os.path.join(here, '..', '..', 'workspace', path)]
    s = None
    last_err = None
    for cand in candidates:
        try:
            s = open(cand, encoding='utf-8').read()
            break
        except Exception as e:
            last_err = str(e)
    if s is None:
        return {'ok': False, 'error': 'cannot open: ' + str(last_err), 'tried': candidates}
    m = re.search(r'function\s+' + re.escape(fn) + r'\s*\(', s)
    if not m:
        return {'ok': False, 'error': 'function not found: ' + fn}
    i = s.index('{', m.start())
    depth = 0
    j = i
    in_str = None
    esc = False
    while j < len(s):
        c = s[j]
        if in_str:
            if esc:
                esc = False
            elif c == '\\':
                esc = True
            elif c == in_str:
                in_str = None
        else:
            if c in ('"', "'", '`'):
                in_str = c
            elif c == '{':
                depth += 1
            elif c == '}':
                depth -= 1
                if depth == 0:
                    break
        j += 1
    src = s[m.start():j+1]
    safe = ''.join(c if ord(c) < 128 else '\\u%04x' % ord(c) for c in src)
    return {'ok': True, 'fn': fn, 'len': len(src), 'start_line': s[:m.start()].count('\n') + 1, 'source': safe}
