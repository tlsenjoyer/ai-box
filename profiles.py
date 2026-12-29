"""Profile model: settings schema, env-file parsing, template, and profile-wide checks.

The schema is the single source for the template shown to users and for the
defaults the launcher exports, so the commented defaults cannot drift.
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from timezone_guard import validate_tz

# Clearcut logging endpoint (play.googleapis.com/log) and the Sentry zone linked into the binary.
AGY_BLOCKED_DOMAINS = 'play.googleapis.com,sentry.io'
# Hosts the Claude Code network docs list as optional telemetry and error reporting (Datadog), plus the
# Statsig proxy and Sentry that older versions used. api.anthropic.com also carries telemetry but cannot
# be blocked; DISABLE_TELEMETRY and friends in docker-compose.yml cover it.
CLAUDE_BLOCKED_DOMAINS = 'datadoghq.com,browser-intake-us5-datadoghq.com,sentry.io,statsig.anthropic.com'
AGENTS = {'claude': 'Claude Code', 'agy': 'Antigravity CLI'}
# Lowercase only: the name becomes part of a Compose project name, which must be lowercase.
NAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]*$')
DEFAULT_MOUNTS = '~/dev,~/.ssh:/home/agent/.ssh,~/.orca,~/.codex/sessions:ro,~/.cache/ms-playwright:/home/agent/.cache/ms-playwright'


class Setting:
    def __init__(self, key, doc, default=None, required=False, value=None, agent_defaults=None,
                 empty_is_value=False):
        self.key, self.doc, self.default, self.required = key, doc, default, required
        self.value = value    # uncommented value written into a new profile
        self.agent_defaults = agent_defaults or {}  # per-agent default overriding `default`
        self.empty_is_value = empty_is_value  # an explicit empty value in the profile is kept, not defaulted


def settings(name='NAME'):
    """All profile settings in template order."""
    return [
        Setting('AGENT', 'Agent of this profile: claude (Claude Code) or agy (Antigravity CLI).', required=True),
        Setting('SOCKS5_PROXY', 'This profile\'s SOCKS5 proxy: socks5://user:pass@host:port. Quote values with $ or #. '
                'Use an IPv4 address to avoid a DoH lookup of the name (see docs/privacy.md).', value=''),
        Setting('SOCKS5_HOST', 'Legacy split form, used only when SOCKS5_PROXY is empty (IPv4 only).'),
        Setting('SOCKS5_PORT', 'Legacy split form: port.'),
        Setting('SOCKS5_USER', 'Legacy split form: user.'),
        Setting('SOCKS5_PASS', 'Legacy split form: password.'),
        Setting('PROXY_SUBSCRIPTION', 'Selected intermediate proxy catalog source.'),
        Setting('PROXY_NODE', 'Selected intermediate proxy node name.'),
        Setting('EXPECTED_EXIT_COUNTRY', 'ISO 3166-1 alpha-2 exit country; empty disables the check.', default=''),
        Setting('TZ', 'Exit IP time zone. Leave empty to detect and confirm on first interactive launch.', default=''),
        Setting('BOX_LOCALE', 'Locale of this profile.', default='en_US.UTF-8'),
        Setting('BOX_HOSTNAME', 'Hostname. By default desktop-XXXXXXX is generated once and kept.', default=''),
        Setting('ALLOW_SHARED_PROXY', '1 allows the same SOCKS5 as another profile of the same agent.', default='0'),
        Setting('MOUNTS', 'Comma-separated host directories mounted into the agent: HOST_PATH[:CONTAINER_PATH][:ro|rw]. '
                'Missing host paths are skipped; ~ and / are refused. Empty disables extra mounts.',
                default=DEFAULT_MOUNTS, empty_is_value=True),
        Setting('COMPOSE_PROJECT', 'Compose project name; set an old name to reuse its volumes.',
                default=f'ai-box-{name}'),
        Setting('BLOCKED_DOMAINS', 'Comma-separated domains (with subdomains) the gateway resolver refuses, e.g. analytics. '
                'An empty value switches the list off.', default='', empty_is_value=True,
                agent_defaults={'agy': AGY_BLOCKED_DOMAINS, 'claude': CLAUDE_BLOCKED_DOMAINS}),
        Setting('HOST_PORTS', 'Comma-separated TCP ports of the host (docker-bridge address) the agent may reach.',
                default=''),
        Setting('BLOCKED_DOCKER_PORTS', 'Comma-separated published Docker ports to keep off the agent\'s localhost, '
                'e.g. a proxy running in Docker.', default=''),
    ]


def default_for(setting, agent):
    return setting.agent_defaults.get(agent, setting.default)


def effective(setting, values, agent):
    """Value the launcher exports for a setting of this profile."""
    if setting.empty_is_value and setting.key in values:
        return values[setting.key]
    return values.get(setting.key) or default_for(setting, agent) or ''


def template(name, agent):
    lines = [f'# ai-box profile "{name}" ({AGENTS[agent]}). Commented settings show their default.', '']
    for setting in settings(name):
        lines.append(f'# {setting.doc}')
        if setting.key == 'AGENT':
            lines.append(f'AGENT={agent}')
        elif setting.required or setting.value is not None:
            lines.append(f'{setting.key}={setting.value}')
        else:
            default = default_for(setting, agent)
            lines.append(f'#{setting.key}={default or ""}')
        lines.append('')
    return '\n'.join(lines)


def parse_env(text):
    """Parse the Compose-style env-file subset: KEY=value, quotes, comments, export."""
    values = {}
    for line in text.splitlines():
        match = re.match(r'\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$', line)
        if not match or line.lstrip().startswith('#'):
            continue
        key, raw = match.group(1), match.group(2).strip()
        if raw[:1] == "'":
            end = raw.find("'", 1)
            value = raw[1:end] if end > 0 else raw[1:]
        elif raw[:1] == '"':
            end = re.search(r'(?<!\\)"', raw[1:])
            value = raw[1:end.start() + 1] if end else raw[1:]
            value = re.sub(r'\\(["\\])', r'\1', value).replace('\\n', '\n')
        else:
            value = re.split(r'(?:^|\s)#', raw, maxsplit=1)[0].strip()
        values[key] = value
    return values


def config_dir(environ=os.environ):
    base = environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')
    return Path(base) / 'ai-box'


def state_dir(environ=os.environ):
    base = environ.get('XDG_STATE_HOME') or str(Path.home() / '.local' / 'state')
    return Path(base) / 'ai-box'


def profiles_dir(environ=os.environ):
    return config_dir(environ) / 'profiles'


def load_all(environ=os.environ):
    """{name: settings dict} for every profile file, sorted by name."""
    directory = profiles_dir(environ)
    if not directory.is_dir():
        return {}
    return {path.stem: parse_env(path.read_text())
            for path in sorted(directory.glob('*.env')) if NAME_RE.match(path.stem)}


def _gateway_config():
    spec = importlib.util.spec_from_file_location('gateway_config', Path(__file__).with_name('gateway-config.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _country_guard():
    spec = importlib.util.spec_from_file_location('country_guard', Path(__file__).with_name('country-guard.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_expected_exit_country(raw):
    """Raise ValueError unless `raw` is empty or a valid ISO 3166-1 alpha-2 code (same rules as the gateway)."""
    _country_guard().expected_country(raw)


def proxy_key(values):
    """Normalized (host, port, user, password) of a profile's SOCKS5, for equality only; never printed.

    Uses the gateway's own parser so every accepted spelling of one proxy compares equal."""
    raw = values.get('SOCKS5_PROXY')
    if raw:
        try:
            host, port, user, password = _gateway_config()._parse(raw)
        except ValueError:
            return (raw,)  # invalid: only an identical string counts as the same
        return (str(host).lower(), str(port), user, password)
    parts = tuple(values.get(k, '') for k in ('SOCKS5_HOST', 'SOCKS5_PORT', 'SOCKS5_USER', 'SOCKS5_PASS'))
    return (parts[0].lower(), *parts[1:]) if any(parts) else ()


def check_blocked_domains(raw):
    """Raise ValueError unless `raw` is a valid BLOCKED_DOMAINS list (same rules as the gateway)."""
    _gateway_config().blocked_domains({'BLOCKED_DOMAINS': raw})


def check_host_ports(raw):
    """Raise ValueError unless `raw` is a valid HOST_PORTS list (same rules as the gateway)."""
    _gateway_config().host_ports({'HOST_PORTS': raw})


def check_blocked_docker_ports(raw):
    """Raise ValueError unless `raw` is a valid BLOCKED_DOCKER_PORTS list (same rules as HOST_PORTS)."""
    _gateway_config().host_ports({'BLOCKED_DOCKER_PORTS': raw}, 'BLOCKED_DOCKER_PORTS')


def is_home_or_ancestor(path):
    """Return True if `path` is the host home directory or an ancestor of it."""
    return Path.home().resolve().is_relative_to(Path(path).resolve())


def parse_mounts(raw):
    """Parse and validate MOUNTS into [(host_path, container_path, mode)]."""
    if not (raw or '').strip():
        return []
    home_path = Path.home()
    entries = []
    for raw_item in raw.split(','):
        item = raw_item.strip()
        if not item:
            raise ValueError('MOUNTS contains an empty entry')
        parts = item.split(':')
        if len(parts) == 1:
            host, target, mode = parts[0], None, 'rw'
        elif len(parts) == 2:
            if parts[1] in ('ro', 'rw'):
                host, target, mode = parts[0], None, parts[1]
            elif parts[1].startswith('/'):
                host, target, mode = parts[0], parts[1], 'rw'
            else:
                raise ValueError(f'MOUNTS invalid target or mode in {item!r}')
        elif len(parts) == 3:
            host, target, mode = parts
            if not target.startswith('/') or mode not in ('ro', 'rw'):
                raise ValueError(f'MOUNTS invalid target or mode in {item!r}')
        else:
            raise ValueError(f'MOUNTS entry has too many ":" fields: {item!r}')
        if host == '~' or host.startswith('~/'):
            host = str(home_path) + host[1:]
        if not os.path.isabs(host):
            raise ValueError(f'MOUNTS host path must be absolute or start with ~/: {item!r}')
        if is_home_or_ancestor(host):
            raise ValueError(f'MOUNTS refuses to mount the home directory or its parent: {item!r}')
        container = target or host
        if not os.path.isabs(container) or os.path.normpath(container) == '/':
            raise ValueError(f'MOUNTS container path must be a non-root absolute path: {item!r}')
        entries.append((host, container, mode))
    return entries


def shared_proxy_peer(name, profile, everyone):
    """Name of another profile of the same agent using the same SOCKS5, if any."""
    key = proxy_key(profile)
    if not key:
        return None
    for other, values in everyone.items():
        if other != name and values.get('AGENT') == profile.get('AGENT') and proxy_key(values) == key:
            return other
    return None


def project_of(name, values):
    """Compose project of a profile: its COMPOSE_PROJECT setting or the derived default."""
    return values.get('COMPOSE_PROJECT') or f'ai-box-{name}'


def project_clash(name, profile, everyone):
    """Name of another profile that maps to the same Compose project, if any."""
    project = project_of(name, profile)
    for other, values in everyone.items():
        if other != name and project_of(other, values) == project:
            return other
    return None


def unquoted_dollar_keys(text):
    """Keys whose value holds a `$` outside single quotes, which Compose would interpolate."""
    keys = []
    for line in text.splitlines():
        match = re.match(r'\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$', line)
        if match and not line.lstrip().startswith('#'):
            raw = match.group(2).strip()
            if raw[:1] != "'" and '$' in re.split(r'(?:^|\s)#', raw, maxsplit=1)[0]:
                keys.append(match.group(1))
    return keys


def defaults_path(environ=os.environ):
    """Path to the per-agent default profile mapping."""
    return state_dir(environ) / 'defaults.json'


def load_defaults(environ=os.environ):
    """Return valid {agent: profile_name} entries from the state file."""
    path = defaults_path(environ)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in AGENTS and isinstance(v, str)}


def write_private_json(path, payload, *, parents=2, prefix='.tmp-'):
    """Write JSON atomically with 0600 file permissions and 0700 parent directories."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = path.parent
    for _ in range(parents):
        parent.chmod(0o700)
        parent = parent.parent
    return write_private(path, json.dumps(payload, ensure_ascii=False, separators=(',', ':')), prefix)


def set_env_value(path, key, value):
    text = path.read_bytes().decode()
    lines = text.splitlines(keepends=True)
    for prefix in (r'(?:export\s+)?', r'#\s*'):
        indices = [i for i, line in enumerate(lines) if re.match(rf'\s*{prefix}{re.escape(key)}\s*=', line)]
        if indices:
            lines[indices[-1]] = f'{key}={value}\n'
            break
    else:
        if text and not text.endswith('\n'):
            lines.append('\n')
        lines.append(f'{key}={value}\n')
    write_private(path, ''.join(lines))


def write_private(path, text, prefix='.tmp-'):
    descriptor, temporary = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def set_default(agent, name, environ=os.environ):
    """Persist `name` as the default profile for `agent` after validating both."""
    if agent not in AGENTS:
        raise ValueError(f'unknown agent {agent!r}; use one of: {", ".join(AGENTS)}')
    everyone = load_all(environ)
    if name not in everyone:
        raise ValueError(f'profile {name} not found')
    profile_agent = everyone[name].get('AGENT')
    if profile_agent != agent:
        raise ValueError(f'profile {name} uses agent {profile_agent or "?"}, not {agent}')
    defaults = load_defaults(environ)
    defaults[agent] = name
    write_private_json(defaults_path(environ), defaults, parents=2, prefix='.defaults-')


def resolve_default(agent, environ=os.environ):
    """Return the validated default profile name for `agent`, or raise ValueError."""
    if agent not in AGENTS:
        raise ValueError(f'unknown agent {agent!r}')
    name = load_defaults(environ).get(agent)
    if not name:
        raise ValueError(f'no default profile configured for {agent}; set one with: ai-box --default {agent} PROFILE')
    everyone = load_all(environ)
    if name not in everyone:
        raise ValueError(f'default profile {name} for {agent} no longer exists; set one with: ai-box --default {agent} PROFILE')
    if everyone[name].get('AGENT') != agent:
        raise ValueError(f'default profile {name} no longer uses agent {agent}; set one with: ai-box --default {agent} PROFILE')
    return name


def exec_default_agent(agent, launcher_path, argv):
    """Execute `ai-box` with the default profile for `agent`, forwarding argv[1:]."""
    try:
        profile = resolve_default(agent)
    except ValueError as error:
        print(f'{Path(argv[0]).name}: {error}', file=sys.stderr)
        return 1
    os.execv(str(launcher_path), [str(launcher_path), profile, *argv[1:]])
