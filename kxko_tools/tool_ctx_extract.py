import os, json

def _san(s):
    return s.encode('ascii', 'backslashreplace').decode('ascii')

def main(arguments):
    path = arguments.get('path', '')
    needle = arguments.get('needle', '')
    before = int(arguments.get('before', 300))
    after = int(arguments.get('after', 300))
    max_occ = int(arguments.get('max_occurrences', 5))
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    if not os.path.exists(path):
        # try workspace-relative fallback
        alt = os.path.join(os.path.dirname(os.getcwd()), 'workspace', arguments.get('path',''))
        if os.path.exists(alt):
            path = alt
        else:
            return {'ok': False, 'error': 'file not found: ' + path}
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        text = f.read()
    matches = []
    start = 0
    while len(matches) < max_occ:
        idx = text.find(needle, start)
        if idx < 0:
            break
        lo = max(0, idx - before)
        hi = min(len(text), idx + len(needle) + after)
        matches.append({'index': idx, 'context': _san(text[lo:hi])})
        start = idx + len(needle)
    return {'ok': True, 'count': len(matches), 'matches': matches}
