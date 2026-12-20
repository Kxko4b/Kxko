def main(arguments):
    import re, os
    path = arguments.get('path', 'index.html')
    candidates = [path, os.path.join(os.getcwd(), path), os.path.join(os.path.dirname(os.getcwd()), 'workspace', path), r'C:\Users\halea\Kxko\workspace\index.html']
    text = None; used = None
    for c in candidates:
        if os.path.exists(c):
            with open(c, 'r', encoding='utf-8', errors='replace') as f: text = f.read()
            used = c; break
    if text is None: return {'ok': False, 'error': 'not found', 'path': path}
    funcs = {}
    for m in re.finditer(r'function\s+(play\w+)\s*\(', text):
        name = m.group(1); start = m.start(); i = text.find('{', m.end())
        if i == -1: continue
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
        funcs[name] = text[start:j+1]
    def flags(body):
        touch_events = ('touchstart' in body or 'touchmove' in body or 'pointerdown' in body or 'pointermove' in body)
        click_controls = ("addEventListener('click'" in body or 'addEventListener("click"' in body or '.onclick' in body or 'data-t=' in body)
        # Cleanup: explicit clear*, OR timer id stored in shared timers[] (cleared by stopAll),
        # OR a cleanupFns.push registration.
        cleanup = ('clearInterval' in body or 'clearTimeout' in body or 'cancelAnimationFrame' in body
                   or 'timers.push' in body or 'cleanupFns.push' in body)
        return {
            'saveBest': 'saveBest(' in body,
            'touch': touch_events or click_controls,
            'touch_events': touch_events,
            'click_controls': click_controls,
            'keyboard': ('keydown' in body or 'keyup' in body),
            'raf': 'requestAnimationFrame' in body,
            'interval': 'setInterval' in body,
            'timeout': 'setTimeout' in body,
            'cleanup': cleanup,
        }
    per = {n: flags(b) for n, b in sorted(funcs.items())}
    return {
        'ok': True, 'bytes': len(text),
        'missing_saveBest': [n for n, f in per.items() if not f['saveBest']],
        'missing_touch': [n for n, f in per.items() if not f['touch']],
        'keyboard_only': [n for n, f in per.items() if f['keyboard'] and not f['touch']],
        'no_cleanup': [n for n, f in per.items() if (f['raf'] or f['interval'] or f['timeout']) and not f['cleanup']],
        'per_function': per,
    }
