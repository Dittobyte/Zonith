"""settings.json: the totk.ini settings the game's settings menu (F1) shows, for a program that offers them itself.

    python tools/settings_manifest.py [--out FILE]

Read from the code that owns each fact, so the file cannot say other than the game does:

    runtime/cfg.c        metas[] (key, default, accepted values, live or read at start: the only place a default
                         lives), sections[] (the totk.ini section a key is written to), DECK[] and GOS[] (the device
                         profiles' defaults)
    runtime/ui/menu.cpp  the tab order (rows in tab_<name>.cpp), their group headings (opt_group) and rows: a call whose first two
                         arguments are "TOTK_<KEY>" and a UiTextId label, its description the last *_DESC id among
                         its arguments; rows in helper functions are found by following the calls from each tab
    runtime/ui_text.c    the text of those ids in every menu language, from the ui_text/<lang>.inc files it includes

Every metas[] key is listed. "menu": false marks a key no row of the menu shows (an older key, a value the game writes
itself such as the Amiibo page's folder, a test switch); a host shows only the menu ones. "range" is what totk.ini
accepts, "slider" what the menu's slider spans. Choices carry the menu's names where the row names them
(opt_choice), else none: the menu builds those lists at run time (window sizes, GPUs, audio devices). The menu hides
some rows while another setting makes them moot (the DLSS rows while scene_upscaler = off); the file lists them all.
The key bindings (bind_*, the Controls tab's own page) are not in metas[] and not here.

tools/make_release.py writes it to the release folder (settings.json, beside VERSION); `python -m installer
--describe` prints it inside the setup's host description (docs/installer.md, "Hosting the setup").
tests/settings_manifest_test.py fails when the menu's code stops matching what this reads.
Stdlib only: the release's Python and a repository's both run it.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORMAT = 1


class ManifestError(Exception):
    pass


def block(text, start):
    """The text between `start` and the `};` that closes its initializer."""
    i = text.index(start)
    return text[i:text.index('};', i)]


# ---- runtime/cfg.c ---------------------------------------------------------------------------------------------------

META = re.compile(r'\{"([A-Z0-9_]+)", "([^"]*)", (?:"([^"]*)"|NULL), (LIVE|RESTART)\}')
PAIR = re.compile(r'\{"([A-Z0-9_]+)", "([^"]*)"\}')


def read_cfg(path):
    text = path.read_text(encoding='utf-8')
    metas = [(key, default, values or None, live == 'LIVE')   # NULL: free text
             for key, default, values, live in META.findall(block(text, 'static const CfgMeta metas[]'))]
    sections = dict(PAIR.findall(block(text, 'section; } sections[]')))
    profiles = {name.lower(): dict(PAIR.findall(block(text, f'{name}[] = {{'))) for name in ('DECK', 'GOS')}
    if len(metas) < 100 or len(sections) < 50:
        raise ManifestError(f'{path}: {len(metas)} metas rows, {len(sections)} sections rows; the tables moved')
    return metas, sections, profiles


# ---- runtime/ui_text.c -----------------------------------------------------------------------------------------------

ESCAPE = re.compile(r'\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|[0-7]{1,3}|.)', re.S)
SIMPLE = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', "'": "'", '\\': '\\', '?': '?', 'a': '\a', 'b': '\b', 'f': '\f',
          'v': '\v'}
ENTRY = re.compile(r'\[(UI_[A-Z0-9_]+)\]\s*=\s*((?:"(?:[^"\\]|\\.)*"\s*)+)')
STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


def c_string(literals):
    """The text of adjacent C string literals; \\x and octal escapes are bytes of the UTF-8 source."""
    raw = bytearray()
    for body in STRING.findall(literals):
        pos = 0
        for m in ESCAPE.finditer(body):
            raw += body[pos:m.start()].encode('utf-8')
            e = m.group(1)
            if e[0] == 'x':
                raw.append(int(e[1:], 16))
            elif e[0] in 'uU':
                raw += chr(int(e[1:], 16)).encode('utf-8')
            elif e[0] in '01234567':
                raw.append(int(e, 8))
            else:
                raw += SIMPLE.get(e, e).encode('utf-8')
            pos = m.end()
        raw += body[pos:].encode('utf-8')
    return raw.decode('utf-8')


DEFINE = re.compile(r'^#define ([A-Z_][A-Z0-9_]*)(?:\(([^)]*)\))?[ \t]+((?:.*\\\n)*.*)$', re.M)


def expand(text):
    """text with its macros replaced by their bodies, as the tables use them: SWKBD(...) (which carries LANG_NAMES)
    opens each table, file names (DLSS_FILE) sit between string literals. A macro the file defines per platform takes
    this platform's body (the #ifdef _WIN32 branch is the first definition)."""
    defines = {}
    for name, params, body in DEFINE.findall(text):
        if name not in defines or sys.platform != 'win32':
            defines[name] = ([p.strip() for p in params.split(',')] if params else None, body.replace('\\\n', '\n'))
    text = DEFINE.sub('', text)
    for _ in range(8):   # nested macros: until nothing is left to replace
        if not defines:
            break
        token = re.compile(r'\b(' + '|'.join(sorted(defines, key=len, reverse=True)) + r')\b')
        out, pos, changed = [], 0, False
        for m in token.finditer(text):
            if m.start() < pos:
                continue
            params, body = defines[m.group(1)]
            if params is None:
                out += [text[pos:m.start()], body]
                pos = m.end()
            else:
                paren = text.find('(', m.end())
                if paren < 0 or text[m.end():paren].strip():
                    continue
                args, end = call_span(text, paren)
                values = dict(zip(params, args))
                out += [text[pos:m.start()],
                        re.sub(r'\b(' + '|'.join(map(re.escape, params)) + r')\b', lambda p: values.get(p.group(1), ''), body)]
                pos = end + 1
            changed = True
        text = ''.join(out) + text[pos:]
        if not changed:
            break
    return text


INCLUDED_TABLE = re.compile(r'^#include "(ui_text/\w+\.inc)"$', re.M)


def read_text(path, languages):
    """{lang: {id: text}} of every text_<lang> table; lang as metas[] MENU_LANG names it (pt-BR, zh-Hans)."""
    source = path.read_text(encoding='utf-8')
    text = expand(INCLUDED_TABLE.sub(lambda m: (path.parent / m.group(1)).read_text(encoding='utf-8'), source))
    by_suffix = {code.lower().replace('-', '_'): code for code in languages}
    tables = {}
    for m in re.finditer(r'static const char \*const text_(\w+)\[UI_TEXT_COUNT\] = \{', text):
        code = by_suffix.get(m.group(1))
        if code is None:   # a game language's software keyboard text (SWKBD_ONLY), no menu text
            continue
        body = text[m.end():text.index('\n};', m.end())]
        table = tables[code] = {}
        for e in ENTRY.finditer(body):
            after = body[e.end():e.end() + 2]
            if after[:1] not in (',', '}', '') and after != '//':
                raise ManifestError(f'{path}: text_{m.group(1)}[{e.group(1)}] goes on past its strings: {after!r}')
            table[e.group(1)] = c_string(e.group(2))
    missing = [code for code in languages if code not in tables]
    if missing or 'en' not in tables:
        raise ManifestError(f'{path}: no text table for {missing or ["en"]}')
    return tables


# ---- runtime/ui/menu.cpp ---------------------------------------------------------------------------------------------

SIGNATURE = re.compile(r'^[A-Za-z_][\w\s\*&:<>,]*?\b([A-Za-z_]\w*)\s*\(')
GROUP = re.compile(r'\bopt_group\((UI_[A-Z0-9_]+)\)')
ROW = re.compile(r'\b(\w+)\(\s*"TOTK_([A-Z0-9_]+)"\s*,\s*(UI_[A-Z0-9_]+)')
ID_ARRAY = re.compile(r'UiTextId (\w+)\[\w*\] = \{([^}]*)\}')
NUMBER = re.compile(r'^-?\d+(\.\d+)?f?$')


def functions(text):
    """{name: body} of the top-level function definitions (a definition opens with `{` at the end of its signature's
    last line and closes with `}` alone at the start of a line)."""
    found, lines, i = {}, text.splitlines(), 0
    while i < len(lines):
        m = SIGNATURE.match(lines[i])
        if not m or lines[i].lstrip().startswith(('return', 'else')):
            i += 1
            continue
        j = i
        while j < len(lines) and not lines[j].rstrip().endswith('{') and ';' not in lines[j]:
            j += 1
        if j >= len(lines) or ';' in lines[j].split('//')[0] and not lines[j].rstrip().endswith('{'):
            i += 1
            continue
        end = j + 1
        while end < len(lines) and lines[end] != '}':
            end += 1
        found.setdefault(m.group(1), '\n'.join(lines[j + 1:end]))
        i = end + 1
    return found


def call_args(text, open_paren):
    """The arguments of the call whose `(` is at open_paren, split at its top-level commas."""
    return call_span(text, open_paren)[0]


def call_span(text, open_paren):
    """call_args and the index of the call's closing `)`."""
    args, depth, cur, i, quote = [], 0, '', open_paren + 1, False
    while i < len(text):
        c = text[i]
        if quote:
            cur += c
            if c == '\\':
                cur += text[i + 1]
                i += 1
            elif c == '"':
                quote = False
        elif c == '"':
            quote, cur = True, cur + c
        elif c in '([{':
            depth, cur = depth + 1, cur + c
        elif c in ')]}':
            if depth == 0:
                args.append(cur.strip())
                return args, i
            depth, cur = depth - 1, cur + c
        elif c == ',' and depth == 0:
            args.append(cur.strip())
            cur = ''
        else:
            cur += c
        i += 1
    raise ManifestError(f'unclosed call: {text[open_paren - 40:open_paren + 40]!r}')


def number(arg):
    return float(arg.rstrip('f')) if NUMBER.match(arg) else None


def walk(name, funcs, arrays, tab, out, stack=()):
    """Append the rows and group headings of function name, following its calls, in the order the menu draws them."""
    body = funcs[name]
    local = {**arrays, **{a: re.findall(r'UI_[A-Z0-9_]+', ids) for a, ids in ID_ARRAY.findall(body)}}
    calls = re.compile(r'\b(' + '|'.join(re.escape(f) for f in funcs if f != name and f not in stack) + r')\s*\(')
    events = [(m.start(), 'group', m.group(1)) for m in GROUP.finditer(body)]
    events += [(m.start(), 'row', m) for m in ROW.finditer(body)]
    events += [(m.start(), 'call', m.group(1)) for m in calls.finditer(body)]
    rows_at = {e[0] for e in events if e[1] == 'row'}
    for pos, kind, what in sorted(events, key=lambda e: e[0]):
        if kind == 'group':
            out.append({'group': what, 'tab': tab})
        elif kind == 'call':
            if pos not in rows_at:   # a helper called with "TOTK_<KEY>" and its label (row_threads) is that row
                walk(what, funcs, arrays, tab, out, stack + (name,))
        else:
            args = call_args(body, what.end(1))
            descs = [a for a in args[2:] if re.fullmatch(r'UI_[A-Z0-9_]+_DESC', a)]
            row = {'key': what.group(2), 'tab': tab, 'call': what.group(1), 'label': what.group(3),
                   'help': descs[-1] if descs else None}
            if what.group(1) == 'opt_choice' and args[2] in local:
                row['names'] = local[args[2]]
            if what.group(1) == 'opt_slider':
                row['slider'] = [number(args[2]), number(args[3])]
                if len(args) > 5 and number(args[5]) is not None:
                    row['step'] = number(args[5])
            if what.group(1) == 'opt_toggle' and len(args) > 3 and args[3] == 'true':   # (key, label, desc, inverted)
                row['inverted'] = True
            out.append(row)


def read_menu(path):
    text = path.read_text(encoding='utf-8')
    order = re.findall(r'UI_MENU_TAB_([A-Z]+)', block(text, 'kTabNames[TAB_COUNT]'))
    tabs, out = [], []
    for tab in map(str.lower, order):
        page = path.with_name(f'tab_{tab}.cpp')
        if not page.exists():
            continue
        # Each tab has its own translation unit. Its static helpers and arrays are local to that page.
        source = page.read_text(encoding='utf-8')
        funcs = functions(source)
        arrays = {a: re.findall(r'UI_[A-Z0-9_]+', ids) for a, ids in ID_ARRAY.findall(source)}
        entry = f'tab_{tab}_rows'
        if entry not in funcs and not re.search(r'\bopt_\w+\("TOTK_', source):
            continue   # a page that draws itself (achievements): no setting rows
        if entry not in funcs:
            raise ManifestError(f'{page}: missing {entry}')
        events = []
        walk(entry, funcs, arrays, tab, events)
        if any('key' in e for e in events):
            tabs.append(tab)
            out.extend(events)
    if len(tabs) < 5:
        raise ManifestError(f'{path}: tabs {tabs}; the tab functions or kTabNames moved')
    return tabs, out


# ---- the manifest ----------------------------------------------------------------------------------------------------

def kind_of(values, step, named):
    """named: the menu names each value (opt_choice), also of a 0|1 key whose unset state is a choice of its own."""
    if values is None:
        return 'string'
    if values == '0|1' and not named:
        return 'bool'
    if '..' in values:
        ends = values.split('..')
        return 'float' if any('.' in e for e in ends) or (step is not None and step != int(step)) else 'int'
    return 'choice'


def texts(tables, id):
    """{lang: text} of id; a language without its own text shows the English one, so it is left out."""
    if id is None:
        return None
    if id not in tables['en']:
        raise ManifestError(f'runtime/ui_text.c has no English text for {id}')
    return {lang: t[id] for lang, t in tables.items() if id in t}


def group_id(ui_id):
    return re.sub(r'^UI_(?:MENU_)?(?:GROUP_)?|_GROUP$', '', ui_id).lower()


def build(root=ROOT):
    metas, sections, profiles = read_cfg(root / 'runtime' / 'cfg.c')
    by_key = {m[0]: m for m in metas}
    languages = by_key['MENU_LANG'][2].split('|')
    tables = read_text(root / 'runtime' / 'ui_text.c', languages)
    tabs, events = read_menu(root / 'runtime' / 'ui' / 'menu.cpp')

    rows, groups, group = {}, {}, {}
    for e in events:
        if 'group' in e:
            group[e['tab']] = group_id(e['group'])
            groups.setdefault(group[e['tab']], {'tab': e['tab'], 'label': texts(tables, e['group'])})
            continue
        if e['key'] not in by_key:
            raise ManifestError(f'runtime/ui/menu.cpp shows TOTK_{e["key"]}, which runtime/cfg.c metas[] lacks')
        if e['help'] is None:
            raise ManifestError(f'runtime/ui/menu.cpp: the row of TOTK_{e["key"]} names no *_DESC text')
        rows.setdefault(e['key'], {**e, 'group': group.get(e['tab'])})
    for tab in tabs:
        if not any(r['tab'] == tab for r in rows.values()):
            raise ManifestError(f'runtime/ui/menu.cpp: no setting rows found on tab {tab}')

    settings = []
    # the menu's rows in the order it draws them, then the keys it does not show in metas[] order
    for key, default, values, live in sorted(metas, key=lambda m: list(rows).index(m[0]) if m[0] in rows else len(rows)):
        row = rows.get(key)
        step = row.get('step') if row else None
        named = bool(row and row.get('names'))
        s = {'key': key.lower(), 'env': 'TOTK_' + key, 'section': sections.get(key),
             'type': kind_of(values, step, named),
             'default': default, 'applies': 'live' if live else 'restart', 'menu': row is not None,
             'tab': row['tab'] if row else None, 'group': row['group'] if row else None,
             'label': texts(tables, row['label']) if row else None, 'help': texts(tables, row['help']) if row else None}
        if values and '..' in values:
            lo, hi = values.split('..')
            s['range'] = [float(lo), float(hi)] if s['type'] == 'float' else [int(lo), int(hi)]
            if step is not None:
                s['step'] = step
            if row and row.get('slider'):   # the menu's slider can span less than totk.ini accepts
                s['slider'] = row['slider']
        elif values and s['type'] == 'choice':
            vals = values.split('|')
            names = row.get('names') if row else None
            # opt_choice: with an empty default the first name is the automatic choice, the key unset
            if names and not default:
                vals = [''] + vals
            if names and len(names) != len(vals):
                raise ManifestError(f'TOTK_{key}: {len(names)} names in runtime/ui/menu.cpp for {len(vals)} values')
            s['choices'] = [{'value': v, 'label': texts(tables, n) if names else None}
                            for v, n in zip(vals, names or [None] * len(vals))]
        if row and row.get('inverted'):
            s['inverted'] = True
        device = {name: p[key] for name, p in profiles.items() if key in p}
        if device:
            s['device_defaults'] = device
        settings.append(s)

    return {
        'format': FORMAT,
        'file': 'totk.ini',
        'languages': languages,
        'profiles': sorted(profiles),
        'tabs': [{'id': t, 'label': texts(tables, 'UI_MENU_TAB_' + t.upper())} for t in tabs],
        'groups': [{'id': g, **v} for g, v in groups.items()],
        'settings': settings,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--out', type=Path, help='write here (default: stdout)')
    ap.add_argument('--root', type=Path, default=ROOT, help='the repository (default: the one holding this file)')
    args = ap.parse_args(argv)
    try:
        text = json.dumps(build(args.root), ensure_ascii=False, indent=1) + '\n'
    except ManifestError as e:
        print(f'settings_manifest: {e}', file=sys.stderr)
        return 1
    if args.out:
        args.out.write_text(text, encoding='utf-8', newline='\n')
    else:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
