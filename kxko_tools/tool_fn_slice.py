def main(arguments):
    import re, os
    path = arguments.get('path', 'index.html')
    fn = arguments.get('fn')
    offset = int(arguments.get('offset', 0))
    length = int(arguments.get('length', 1200))
    if not os.path.isabs(path):
        cand = os.path.join(os.getcwd(), path)
        if not os.path.exists(cand):
            cand = os.path.join(os.path.dirname(os.getcwd()), path)
        path = cand
    text = open(path, encoding='utf-8', errors='replace').read()
    m = re.search(r'function\s+' + re.escape(fn) + r'\s*\(', text)
    if not m:
        return {'ok': False, 'error': 'function not found: ' + str(fn)}
    i = text.find('{', m.end())
    depth = 0; j = i; in_str = None; esc = False
    while j < len(text):
        ch = text[j]
        if in_str:
            if esc: esc = False
            elif ch == '\\': esc = True
            elif ch == in_str: in_str = None
        else:
            if ch in ('"', "'", '`'): in_str = ch
            elif ch == '{': depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0: break
        j += 1
    src = text[m.start():j+1]
    sl = src[offset:offset+length]
    sl = sl.encode('ascii', 'backslashreplace').decode('ascii')
    return {'ok': True, 'fn': fn, 'len': len(src), 'offset': offset, 'slice': sl}
