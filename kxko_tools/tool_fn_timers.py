def main(arguments):
    import re, os
    path = arguments.get('path', 'index.html')
    fn = arguments.get('fn')
    ctx = int(arguments.get('context', 90))
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    text = open(path, encoding='utf-8', errors='replace').read()
    m = re.search(r'function\s+' + re.escape(fn) + r'\s*\(', text)
    if not m:
        return {'ok': False, 'error': 'function not found: ' + str(fn)}
    i = text.find('{', m.end())
    depth = 0
    j = i
    in_str = None
    esc = False
    while j < len(text):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'", '`'):
                in_str = ch
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    break
        j += 1
    src = text[i:j+1]
    pat = re.compile(r'setTimeout|setInterval|requestAnimationFrame|clearTimeout|clearInterval|cancelAnimationFrame|timers\.push|cleanupFns\.push|addEventListener|removeEventListener')
    hits = []
    for mm in pat.finditer(src):
        s = max(0, mm.start() - ctx)
        e = min(len(src), mm.end() + ctx)
        snippet = src[s:e].replace('\n', ' ')
        snippet = ''.join(c if ord(c) < 128 else '?' for c in snippet)
        hits.append({'at': mm.start(), 'call': mm.group(0), 'snippet': snippet})
    return {'ok': True, 'fn': fn, 'len': len(src), 'hit_count': len(hits), 'hits': hits}
