def main(arguments):
    import re, os
    path = arguments.get('path', 'index.html')
    if not os.path.isabs(path):
        # workspace-relative: try cwd then parent search
        cand = os.path.join(os.getcwd(), path)
        if not os.path.exists(cand):
            cand = os.path.join(os.path.dirname(os.getcwd()), path)
        path = cand
    text = open(path, encoding='utf-8', errors='replace').read()
    # find play* functions via brace matching
    results = []
    for m in re.finditer(r'function\s+(play\w+)\s*\(', text):
        name = m.group(1)
        start = m.start()
        # find opening brace of function body: first { after )
        i = text.find('{', m.end())
        if i < 0:
            continue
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
        src = text[start:j+1]
        def count(pat):
            return len(re.findall(pat, src))
        intervals = count(r'setInterval\s*\(')
        timeouts = count(r'setTimeout\s*\(')
        rafs = count(r'requestAnimationFrame\s*\(')
        # stored assignments: var = setInterval / = setTimeout / = requestAnimationFrame (incl timers.push(set...))
        pushed = count(r'timers\.push\s*\(\s*set')
        pushed_raf = count(r'timers\.push\s*\(\s*requestAnimationFrame')
        assigned_iv = count(r'=\s*setInterval\s*\(')
        assigned_to = count(r'=\s*setTimeout\s*\(')
        assigned_raf = count(r'=\s*requestAnimationFrame\s*\(')
        clears_iv = count(r'clearInterval\s*\(')
        clears_to = count(r'clearTimeout\s*\(')
        cancels_raf = count(r'cancelAnimationFrame\s*\(')
        cleanup_push = count(r'cleanupFns\.push')
        # anonymous timers: setInterval/setTimeout not preceded by = or push(
        anon_iv = len(re.findall(r'(?<![\w.])setInterval\s*\(', src)) - assigned_iv - pushed
        anon_to = len(re.findall(r'(?<![\w.])setTimeout\s*\(', src)) - assigned_to - count(r'timers\.push\s*\(\s*setTimeout')
        # document/window listeners
        doc_listeners = count(r'document\.addEventListener')
        win_listeners = count(r'window\.addEventListener')
        removes = count(r'removeEventListener')
        flags = []
        if intervals and not (pushed or assigned_iv):
            flags.append('interval-not-stored')
        if timeouts and not (pushed or assigned_to):
            flags.append('timeout-not-stored')
        if rafs and not cancels_raf and not pushed_raf and not assigned_raf:
            flags.append('raf-never-cancelled')
        if rafs and cancels_raf == 0 and assigned_raf:
            flags.append('raf-stored-not-cancelled')
        if (doc_listeners or win_listeners) and not removes and not cleanup_push:
            flags.append('global-listener-no-cleanup')
        if anon_iv > 0:
            flags.append('anon-interval')
        if anon_to > 0:
            flags.append('anon-timeout')
        results.append({
            'fn': name, 'len': len(src),
            'setInterval': intervals, 'setTimeout': timeouts, 'raf': rafs,
            'pushed_timers': pushed, 'assigned_iv': assigned_iv, 'assigned_to': assigned_to, 'assigned_raf': assigned_raf,
            'clearInterval': clears_iv, 'clearTimeout': clears_to, 'cancelRAF': cancels_raf,
            'cleanupFns_push': cleanup_push,
            'doc_listeners': doc_listeners, 'win_listeners': win_listeners, 'removeEventListener': removes,
            'flags': flags,
        })
    return {'ok': True, 'path': path, 'functions': results}
