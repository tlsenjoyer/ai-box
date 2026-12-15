"""Local Orca Computer Use for windows missing from the AT-SPI tree."""
import argparse
from collections import Counter
import os
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


ACTIONS = ('click', 'type-text')


def hypr(query):
    return json.loads(subprocess.check_output(['hyprctl', '-j', query], timeout=5))


def application(client):
    name = client['class'] or client['initialClass']
    return dict(name=name, bundleId=name, pid=client['pid'])


def shown(client):
    # Hyprland reports clients on hidden workspaces as visible, and grim copies the screen region.
    if not client['visible'] or client['hidden']:
        return False
    name = client['workspace']['name']
    return any(name == (m['specialWorkspace']['name'] or m['activeWorkspace']['name'])
               for m in hypr('monitors'))


def window(client, index):
    x, y = client['at']
    width, height = client['size']
    return dict(index=index, id='hypr-' + client['stableId'], title=client['title'], x=x, y=y,
                width=width, height=height, isMinimized=client['hidden'],
                isOffscreen=not shown(client), screenIndex=client.get('monitor'))


def dispatch(command):
    reply = subprocess.check_output(['hyprctl', 'eval', f'hl.dispatch(hl.dsp.{command})'],
                                    timeout=5, text=True)
    if reply.strip() != 'ok':
        raise ValueError(f'Hyprland refused action: {reply.strip()}')


def perform(client, opts):
    address = client['address']
    if not re.fullmatch(r'0x[0-9a-fA-F]+', address):
        raise ValueError('Invalid Hyprland window address')

    def focused():
        current = hypr('activewindow')
        return (all(current.get(k) == client[k] for k in ('address', 'stableId', 'pid', 'size', 'at'))
                and current['visible'] and not current['hidden'] and current.get('acceptsInput', True))

    if opts.command == 'type-text':
        text = sys.stdin.buffer.read() if opts.text_stdin else opts.text.encode()
        if b'\0' in text:
            raise ValueError('Text contains NUL')
    elif opts.command == 'click' and not (0 <= opts.x < client['size'][0] and 0 <= opts.y < client['size'][1]):
        raise ValueError('Coordinates outside window')
    if opts.restore_window and not focused():
        dispatch(f"focus({{window='address:{address}'}})")
        time.sleep(0.3)
    if not focused():
        raise ValueError('Target not focused or geometry changed. Check the window before using --restore-window')
    if opts.command == 'type-text':
        subprocess.run(['wtype', '-'], input=text, check=True, timeout=30)
    elif opts.command == 'click':
        x, y = client['at'][0] + opts.x, client['at'][1] + opts.y
        dispatch(f'cursor.move({{x={x},y={y}}})')
        if hypr('cursorpos') != dict(x=x, y=y) or not focused():
            raise ValueError('Cursor or focus changed before click')
        button = {'left': 272, 'right': 273, 'middle': 274}[opts.mouse_button]
        dispatch(f"send_shortcut({{mods='',key='mouse:{button}',window='address:{address}'}})")
        # Hyprland 0.57 holds dispatched button events until the client's next pointer event, so a
        # GTK button would wait for its release. A one-pixel move inside the window delivers them.
        dispatch(f'cursor.move({{x={x + (1 if opts.x == 0 else -1)},y={y}}})')
        dispatch(f'cursor.move({{x={x},y={y}}})')


def match_title(native, title, clients):
    matches = [c for c in clients if c['pid'] == native['app']['pid'] and c['title'] == title]
    if len(matches) != 1 or sum(w['title'] == title for w in native['windows']) != 1:
        raise ValueError('Cannot uniquely match the Orca window in Hyprland')
    return matches[0]


def native_target(native, opts, clients):
    # Orca and Hyprland can enumerate the same windows in different orders.
    windows = [w for w in native['windows']
               if (opts.window_id is None or opts.window_id == str(w['id']))
               and (opts.window_index is None or opts.window_index == w['index'])]
    if len(windows) != 1:
        raise ValueError('Specify one current Orca window')
    win = windows[0]
    client = match_title(native, win['title'], clients)
    if not client['mapped']:
        raise ValueError('Target window is not mapped')
    return client, window(client, win['index'])


def hyprland_windows(native, opts, clients):
    query = f"pid:{native['app']['pid']}" if native else opts.app.casefold()
    matches = [c for c in clients if c['mapped'] and query in (application(c)['name'].casefold(), f"pid:{c['pid']}")]
    if not matches:
        raise ValueError('No matching Hyprland window. Use --app pid:N from list-apps')
    if len({c['pid'] for c in matches}) != 1:
        raise ValueError('Ambiguous application, use --app pid:N')
    windows = [window(c, i) for i, c in enumerate(matches)]
    return list(zip(matches, windows))


def hyprland_target(pairs, opts):
    candidates = [(c, w) for c, w in pairs
                  if opts.window_id is None or opts.window_id == w['id']]
    if opts.window_index is not None and opts.command == 'get-app-state' and not opts.restore_window:
        candidates = [(c, w) for c, w in candidates if w['index'] == opts.window_index]
    elif opts.window_index not in (None, 0):
        raise ValueError('Use --window-id for input')
    if len(candidates) != 1:
        raise ValueError('Specify one current window with --window-id from list-windows')
    return candidates[0]


def operate(opts, native):
    clients = hypr('clients')
    if native and not opts.hypr_id:
        client, win = native_target(native, opts, clients)
    else:
        pairs = hyprland_windows(native, opts, clients)
        if opts.command == 'list-windows':
            app = application(pairs[0][0])
            return dict(app=app, windows=[dict(w, app=app) for _, w in pairs])
        client, win = hyprland_target(pairs, opts)
    app = application(client)
    action = opts.command in ACTIONS
    if action or opts.restore_window:
        perform(client, opts)
    state = dict(id=str(uuid.uuid4()), app=app, window=win, coordinateSpace='window',
                 treeText='', elementCount=0, focusedElementId=None, disabledElementIndexes=[],
                 truncation=dict(truncated=False))
    result = dict(snapshot=state, screenshot=None,
                  screenshotStatus=dict(state='skipped', reason='no_screenshot_flag'))
    if action:
        result['action'] = dict(path='foreground', actionName=opts.command,
                                verification=dict(state='unverified'))
    if not opts.no_screenshot:
        try:
            if action or opts.restore_window:
                stable_id = client['stableId']
                client = next((c for c in hypr('clients') if c['stableId'] == stable_id
                               and c['pid'] == app['pid']), None)
                if not client:
                    raise ValueError('Window closed')
                state['window'] = window(client, win['index'])
            if not shown(client):
                raise ValueError('Window is not on screen, use --restore-window')
            add_screenshot(result, state['window'])
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if not action:
                raise
            result['screenshotStatus'] = dict(state='failed', reason=str(error))
    return result


def add_screenshot(result, win):
    geometry = '{x},{y} {width}x{height}'.format(**win)
    files = Path(BRIDGE_DIR) / 'files'
    files.mkdir(exist_ok=True)
    target = files / f"{uuid.uuid4()}-screenshot.png"
    try:
        subprocess.run(['grim', '-s', '1', '-g', geometry, str(target)], check=True, timeout=10)
        if target.stat().st_size > int(MAX_COPY):
            raise ValueError('Screenshot exceeds the bridge file limit')
    except (OSError, ValueError, subprocess.SubprocessError):
        target.unlink(missing_ok=True)
        raise
    result['screenshotStatus'] = dict(state='captured', metadata=dict(engine='grim', windowId=win['id']))
    result['screenshot'] = dict(format='png', width=win['width'], height=win['height'], scale=1,
                                path=f'{CONTAINER_DIR}/files/{target.name}', dataOmitted=True)


def display(result):
    if 'apps' in result:
        for app in result['apps']:
            print(f"{app['name']}  pid:{app['pid']}  {app.get('bundleId', '')}")
    elif 'windows' in result:
        for win in result['windows']:
            print('[{index}] id:{id} "{title}" ({width}x{height} @ {x},{y})'.format(**win))
    else:
        print('{name} (pid {pid}, {bundleId})'.format(**result['snapshot']['app']))
        win = result['snapshot']['window']
        print('  Window: index:{index} id:{id} "{title}" ({width}x{height} @ {x},{y})'.format(**win))
        if result['snapshot'].get('treeText'):
            print(result['snapshot']['treeText'])
        if 'action' in result:
            print('  Action sent (unverified):', result['action']['actionName'])
        if result['screenshot']:
            print('  Screenshot:', result['screenshot']['path'])
        else:
            status = result['screenshotStatus']
            print('  Screenshot', status['state'], status.get('reason', ''))


def read_orca(args, opts):
    # A native snapshot owns the AT-SPI indexes. Keep it even if only the image failed.
    reply = subprocess.run([BINARY, *args], capture_output=True, stdin=subprocess.DEVNULL)
    try:
        payload = json.loads(reply.stdout)
    except ValueError:
        sys.stderr.buffer.write(reply.stderr)
        raise
    if not payload['ok']:
        if payload['error']['code'] in ('app_not_found', 'window_not_found') and opts.app:
            return None
        if opts.json:
            print(json.dumps(payload))
        else:
            print(payload['error']['message'], file=sys.stderr)
        sys.exit(reply.returncode or 1)
    result = payload['result']
    if opts.command == 'list-apps':
        apps = result['apps']
        known = {app['pid'] for app in apps}
        for c in hypr('clients'):
            if c['mapped'] and c['pid'] not in known:
                apps.append(dict(application(c), isRunning=True, lastUsedAt=None, useCount=None))
                known.add(c['pid'])
    elif args[1] == 'list-windows':
        windows = result['windows']
        clients = [c for c in hypr('clients') if c['pid'] == result['app']['pid']]
        native_titles = Counter(w['title'] for w in windows)
        titles = Counter(c['title'] for c in clients)
        for c in clients:
            if c['mapped'] and not (native_titles[c['title']] == titles[c['title']] == 1):
                windows.append(dict(window(c, len(windows)), app=result['app']))
    elif not opts.no_screenshot and not result.get('screenshot'):
        state = result['snapshot']
        try:
            listing = subprocess.check_output([BINARY, 'computer', 'list-windows', '--app',
                                               f"pid:{state['app']['pid']}", '--json'], timeout=10)
            native = json.loads(listing)['result']
            client = match_title(native, state['window']['title'], hypr('clients'))
            if not shown(client):
                raise ValueError('Window is not on screen')
            add_screenshot(result, window(client, 0))
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
            result['screenshotStatus'] = dict(state='failed', reason=str(error))
    return payload


class Options(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parse(args):
    parser = Options(allow_abbrev=False, add_help=False)
    parser.add_argument('command')
    parser.add_argument('--app')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--no-screenshot', action='store_true')
    parser.add_argument('--environment', choices=['local'])
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--window-id')
    group.add_argument('--window-index', type=int)
    action = args[1] in ACTIONS
    if action or args[1] == 'get-app-state':
        parser.add_argument('--restore-window', action='store_true')
    if args[1] == 'get-app-state':
        # Output shaping only: Orca applies these to native snapshots, Hyprland ones have no tree.
        for flag in ('--query', '--max-elements', '--screenshot-scale', '--screenshot-max-edge',
                     '--screenshot-format'):
            parser.add_argument(flag)
        parser.add_argument('--full-tree', action='store_true')
    if args[1] == 'click':
        parser.add_argument('--x', type=int)
        parser.add_argument('--y', type=int)
        parser.add_argument('--mouse-button', choices=['left', 'middle', 'right'], default='left')
    if args[1] == 'type-text':
        text = parser.add_mutually_exclusive_group()
        text.add_argument('--text')
        text.add_argument('--text-stdin', action='store_true')
    opts, other = parser.parse_known_args(args[1:])
    if other and (opts.window_id or '').startswith('hypr-'):
        raise ValueError(f'{other[0]} is not supported for Hyprland window IDs')
    if (other or (not opts.app and opts.command != 'list-apps')
            or (opts.command == 'click' and (opts.x is None or opts.y is None))
            or (opts.command == 'type-text' and opts.text is None and not opts.text_stdin)):
        os.execvp(BINARY, [BINARY, *args])
    return opts


def main(args):
    json_output = '--json' in args
    request_id = str(uuid.uuid4())
    try:
        opts = parse(args)
        # Never probe Orca with an action: even a failed reply can follow successful input.
        opts.hypr_id = (opts.window_id or '').startswith('hypr-')
        local = opts.command in ACTIONS or opts.hypr_id
        if local:
            args = ['computer', 'list-windows', '--app', opts.app, '--json']
        elif not opts.json:
            args = [*args, '--json']
        payload = read_orca(args, opts)
        if payload is None or local:
            result = operate(opts, payload and payload['result'])
            payload = dict(id=request_id, ok=True, result=result)
        if opts.json:
            print(json.dumps(payload))
        else:
            display(payload['result'])
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        if json_output:
            print(json.dumps(dict(id=request_id, ok=False, error=dict(code='hyprland_error', message=str(error)))))
        else:
            print(f'ai-box: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    BINARY, BRIDGE_DIR, MAX_COPY, CONTAINER_DIR = sys.argv[1:5]
    sys.exit(main(sys.argv[5:]))
