"""Profile model: settings schema, env-file parsing, template, and profile-wide checks.

The schema is the single source for the template shown to users and for the
defaults the launcher exports, so the commented defaults cannot drift.
"""
import importlib.util
import os
import re
from pathlib import Path

# Clearcut logging endpoint (play.googleapis.com/log) and the Sentry zone linked into the binary.
AGY_BLOCKED_DOMAINS = 'play.googleapis.com,sentry.io'
# Hosts the Claude Code network docs list as optional telemetry and error reporting (Datadog), plus the
# Statsig proxy and Sentry that older versions used. api.anthropic.com also carries telemetry but cannot
# be blocked; DISABLE_TELEMETRY and friends in docker-compose.yml cover it.
CLAUDE_BLOCKED_DOMAINS = 'datadoghq.com,browser-intake-us5-datadoghq.com,sentry.io,statsig.anthropic.com'
AGENTS = {'claude': 'Claude Code', 'agy': 'Antigravity CLI'}
# Lowercase only: the name becomes part of a Compose project name, which must be lowercase.
NAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]*$')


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
        Setting('PROJECTS_DIR', 'Projects directory the agent may read and write. Required; ~/ is expanded.',
                required=True, value='~/dev'),
        Setting('SOCKS5_PROXY', 'This profile\'s SOCKS5 proxy: socks5://user:pass@host:port. Quote values with $ or #. '
                'Use an IPv4 address to avoid a DoH lookup of the name (see README).', value=''),
        Setting('SOCKS5_HOST', 'Legacy split form, used only when SOCKS5_PROXY is empty (IPv4 only).'),
        Setting('SOCKS5_PORT', 'Legacy split form: port.'),
        Setting('SOCKS5_USER', 'Legacy split form: user.'),
        Setting('SOCKS5_PASS', 'Legacy split form: password.'),
        Setting('EXPECTED_EXIT_COUNTRY', 'ISO 3166-1 alpha-2 exit country; empty disables the check.', default=''),
        Setting('TZ', 'Time zone of this profile.', default='Europe/Amsterdam'),
        Setting('BOX_LOCALE', 'Locale of this profile.', default='en_US.UTF-8'),
        Setting('BOX_HOSTNAME', 'Hostname. By default desktop-XXXXXXX is generated once and kept.', default=''),
        Setting('GIT_NAME', 'Git author name; by default the host git identity is used.', default=''),
        Setting('GIT_EMAIL', 'Git author email; by default the host git identity is used.', default=''),
        Setting('ALLOW_SHARED_PROXY', '1 allows the same SOCKS5 as another profile of the same agent.', default='0'),
        Setting('HOST_SSH_DIR', 'Host SSH directory mounted for the agent.', default='~/.ssh'),
        Setting('COMPOSE_PROJECT', 'Compose project name; set an old name to reuse its volumes.',
                default=f'ai-box-{name}'),
        Setting('BLOCKED_DOMAINS', 'Comma-separated domains (with subdomains) the gateway resolver refuses, e.g. analytics. '
                'An empty value switches the list off.', default='', empty_is_value=True,
                agent_defaults={'agy': AGY_BLOCKED_DOMAINS, 'claude': CLAUDE_BLOCKED_DOMAINS}),
        Setting('HOST_PORTS', 'Comma-separated TCP ports of the host (docker-bridge address) the agent may reach.',
                default=''),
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
