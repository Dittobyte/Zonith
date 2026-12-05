"""What a program that hosts the setup (the Dittobyte launcher) needs to drive it without the window:
`python -m installer --describe` prints it as one JSON object (docs/installer.md, "Hosting the setup").

    format      1; a change that breaks a reader raises it
    release     this setup's release string: an install is current when its totk-install.json "release" equals it
    inputs      the command line's options, read from its parser: flag, kind (file, folder, language, switch),
                whether a first install needs it, help
    languages   the game languages --lang takes; need_firmware: those whose text needs the firmware folder
    steps       the step ids in order, as the start event lists them
    exit_codes  what the CLI's exit code means
    text        {lang: {id: text}} of the setup's catalogs without the window's own lines, to render the events'
                ids (step.<id>, phase.<step>.<phase>, message ids) in the player's language
    install     the install folder's layout: the state file, totk.ini, the game, the saves, logs and mods folders
    recent      the per-user file of the window's last install folder and sources (recent.py)
    settings    settings.json (tools/settings_manifest.py): the totk.ini settings of the game's settings menu; in a
                repository made from the sources on the spot

Nothing here reads the player's files: the output depends on the setup alone.
"""
import json
import sys

from . import ini, recent
from . import state as statefile
from .events import GAME_EXE
from .guilogic import TEXT, UI_LANGUAGES
from .layout import EXE

FORMAT = 1
EXIT_CODES = {'0': 'ok', '1': 'failed', '2': 'usage', '3': 'cancelled'}
KINDS = {'FILE': 'file', 'DIR': 'folder', 'CODE': 'language'}
# The install folder (docs/installer.md, "Installer"; runtime/main.c portable_paths)
INSTALL = {'state': statefile.NAME, 'ini': 'totk.ini', 'game': GAME_EXE, 'saves': 'profile', 'logs': 'logs',
           'mods': 'mods', 'build_kit': 'build-kit' if EXE else None}


def inputs(parser, first_install):
    found = []
    for action in parser._actions:   # argparse keeps the options in the order add_argument gave them
        if not action.option_strings or action.dest in ('help', 'describe'):
            continue
        found.append({'name': action.dest, 'flag': action.option_strings[0],
                      'kind': KINDS.get(action.metavar, 'switch' if action.nargs == 0 else 'text'),
                      'first_install': action.dest in first_install, 'help': action.help})
    return found


def window_text():
    """The catalogs without the window's own lines (ui.*, launcher.*)."""
    text = {}
    for lang in UI_LANGUAGES:
        catalog = json.loads((TEXT / f'{lang}.json').read_text(encoding='utf-8'))
        text[lang] = {k: v for k, v in catalog.items() if not k.startswith(('ui.', 'launcher.'))}
    return text


def settings(layout):
    """settings.json of the release, or in a repository the manifest built from the runtime's sources."""
    path = layout.root / 'settings.json'
    if path.is_file():
        return json.loads(path.read_text(encoding='utf-8'))
    if not layout.dev:
        return None
    sys.path.insert(0, str(layout.tools))
    import settings_manifest
    return settings_manifest.build(layout.root)


def describe(layout, parser, first_install, steps):
    return {
        'format': FORMAT,
        'release': layout.release,
        'inputs': inputs(parser, first_install),
        'languages': list(ini.LANGUAGES),
        'need_firmware': list(ini.NEED_SHARED_FONTS),
        'steps': [s.id for s in steps],
        'exit_codes': EXIT_CODES,
        'text': window_text(),
        'install': INSTALL,
        'recent': str(recent.path()),
        'settings': settings(layout),
    }


def print_description(layout, parser, first_install, steps, out=None):
    out = out or sys.stdout
    out.write(json.dumps(describe(layout, parser, first_install, steps), ensure_ascii=False) + '\n')
    out.flush()
