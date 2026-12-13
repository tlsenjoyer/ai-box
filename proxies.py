"""Local catalog and safe import of Mihomo proxy subscriptions."""
import base64
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import parse_qsl, unquote, urlsplit
from urllib.request import Request, urlopen

import yaml

import profiles

PROXY_TYPES = {'ss', 'socks5', 'http', 'vmess', 'vless', 'trojan', 'hysteria2', 'wireguard',
               'ssh', 'snell', 'tuic', 'anytls', 'mieru', 'hysteria'}
PROXY_FIELDS = {'name', 'type', 'server', 'port', 'username', 'password', 'cipher', 'uuid', 'alterId',
                'udp', 'tls', 'sni', 'servername', 'skip-cert-verify', 'client-fingerprint', 'alpn',
                'network', 'flow', 'packet-encoding', 'plugin', 'plugin-opts', 'obfs', 'obfs-password',
                'auth', 'auth-str', 'private-key', 'public-key', 'reserved', 'peer', 'ip', 'ipv6',
                'up', 'down', 'ports', 'version', 'ca', 'certificate', 'private-key', 'heartbeat-interval',
                'ws-opts', 'grpc-opts', 'h2-opts', 'http-opts', 'reality-opts', 'smux', 'ech-opts',
                'password', 'token', 'flow', 'client-id', 'hy2-opts', 'obfs-opts', 'udp-over-tcp',
                'ip-version', 'tfo', 'mptcp', 'xhttp-opts', 'encryption', 'bbr-profile'}
NESTED_FIELDS = {'path', 'headers', 'host', 'mode', 'service-name', 'servername', 'public-key', 'short-id',
                 'fingerprint', 'password', 'obfs', 'auth', 'auth-str', 'key', 'id', 'cert', 'private-key',
                 'alpn', 'allow-insecure', 'disable-sni', 'initial-window-size', 'max-frame-size', 'padding',
                 'plugin', 'plugin-opts', 'up', 'down', 'bandwidth', 'receive-window', 'enable', 'no-delay',
                 'heartbeat-interval', 'min-streams', 'protocol', 'udp', 'fast-open', 'Host',
                 'support-x25519mlkem768', 'reuse-settings', 'max-connections', 'max-concurrency',
                 'c-max-reuse-times', 'h-max-request-times', 'h-max-reusable-secs', 'h-keep-alive-period',
                 'Accept', 'Origin', 'Referer', 'Accept-Language', 'no-grpc-header', 'x-padding-bytes',
                 'x-padding-obfs-mode', 'x-padding-key', 'x-padding-header', 'x-padding-placement',
                 'x-padding-method', 'uplink-http-method', 'session-placement', 'session-key', 'session-table',
                 'session-length', 'seq-placement', 'seq-key', 'uplink-data-placement', 'uplink-data-key',
                 'uplink-chunk-size', 'sc-max-each-post-bytes', 'sc-min-posts-interval-ms'}
DOMAIN_RE = profiles._gateway_config().DOMAIN_RE


def _catalog_path():
    return profiles.config_dir() / 'proxies.json'


def _valid_name(value):
    return (isinstance(value, str) and 0 < len(value) <= 128 and value == value.strip()
            and value.isprintable())


def _catalog():
    path = _catalog_path()
    if not path.exists():
        return {'manual': {}, 'subscriptions': {}}
    try:
        value = json.loads(path.read_text())
        if set(value) != {'manual', 'subscriptions'} or not isinstance(value['manual'], dict) or not isinstance(value['subscriptions'], dict):
            raise ValueError
        return value
    except (OSError, ValueError, TypeError):
        raise ValueError('local proxy catalog is invalid') from None


def load_catalog():
    """Return the shared catalog shape consumed by the launcher and proxy commands."""
    return _catalog()


def add_manual_nodes(nodes):
    """Add validated parsed nodes to the manual catalog without replacing existing names."""
    catalog = _catalog()
    duplicate = set(catalog['manual']) & set(nodes)
    if duplicate:
        raise ValueError('manual proxy node already exists: ' + ', '.join(sorted(duplicate)))
    catalog['manual'].update(nodes)
    _write_catalog(catalog)


def _write_catalog(value):
    path = _catalog_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    descriptor, temporary = tempfile.mkstemp(prefix='.proxies-', dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _no_aliases(text):
    if len(text.encode()) > 5 * 1024 * 1024:
        raise ValueError('subscription is too large')
    try:
        if any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for token in yaml.scan(text)):
            raise ValueError('YAML anchors and aliases are unsupported')
    except yaml.YAMLError:
        raise ValueError('invalid Mihomo YAML') from None


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in mapping:
                raise ValueError('duplicate YAML key')
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _scalar(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_scalar(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _scalar(v) for k, v in value.items() if isinstance(k, str) and k in NESTED_FIELDS}
    raise ValueError('unsupported proxy value')


def parse_proxies(text):
    """Parse explicit Mihomo `proxies` YAML and return sanitized node dictionaries."""
    _no_aliases(text)
    try:
        document = yaml.load(text, Loader=_UniqueLoader)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError('invalid Mihomo YAML') from None
    if not isinstance(document, dict) or not isinstance(document.get('proxies'), list):
        raise ValueError('subscription must contain an explicit proxies list')
    return _validated_nodes(document['proxies'])


def _validated_nodes(items):
    nodes = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('invalid proxy entry')
        name, kind = item.get('name'), item.get('type')
        if not _valid_name(name) or name in nodes:
            raise ValueError('invalid or duplicate proxy name')
        if not isinstance(kind, str) or kind not in PROXY_TYPES:
            raise ValueError('unsupported proxy type')
        host, port = item.get('server'), item.get('port')
        if not isinstance(host, str) or len(host) > 253 or not DOMAIN_RE.fullmatch(host.lower()):
            raise ValueError('invalid proxy server')
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError('invalid proxy port')
        required = {'ss': ('cipher', 'password'), 'vmess': ('uuid',), 'vless': ('uuid',),
                    'trojan': ('password',), 'hysteria2': ('password',), 'wireguard': ('private-key',)}
        if any(not item.get(field) for field in required.get(kind, ())):
            raise ValueError('proxy is missing required parameters')
        for field in ('username', 'password', 'cipher', 'uuid', 'sni', 'servername', 'network', 'flow'):
            if field in item and not isinstance(item[field], str):
                raise ValueError('invalid proxy parameter')
        for field in ('tls', 'udp', 'skip-cert-verify'):
            if field in item and not isinstance(item[field], bool):
                raise ValueError('invalid proxy option')
        if kind in ('vless', 'vmess') and not re.fullmatch(
                r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', item['uuid'], re.I):
            raise ValueError('invalid proxy UUID')
        clean = {key: _scalar(value) for key, value in item.items() if key in PROXY_FIELDS}
        clean.update(name=name, type=kind, server=host, port=port)
        nodes[name] = clean
    if not nodes:
        raise ValueError('subscription contains no proxies')
    return nodes


def _share_link(line):
    if (re.search(r'[\s\x00-\x1f\x7f]|%(?![\da-fA-F]{2})', line)
            or line.count('#') != 1):
        raise ValueError
    uri = urlsplit(line)
    if (uri.scheme not in ('vless', 'hysteria2') or uri.path not in ('', '/')
            or uri.netloc.count('@') != 1 or not uri.username or uri.password is not None
            or not uri.hostname):
        raise ValueError
    credential = unquote(uri.username, errors='strict')
    node = dict(name=unquote(uri.fragment, errors='strict'), type=uri.scheme,
                server=uri.hostname, port=uri.port)
    options = {}
    for key, value in parse_qsl(uri.query, strict_parsing=True, keep_blank_values=True, errors='strict'):
        if not value or key in options or not value.isprintable():
            raise ValueError
        options[key] = value
    if 'sni' in options and not DOMAIN_RE.fullmatch(options['sni'].lower()):
        raise ValueError
    if not credential.isprintable():
        raise ValueError
    if uri.scheme == 'vless':
        if (options.pop('encryption', 'none') != 'none'
                or options.pop('type', 'tcp') != 'tcp'):
            raise ValueError
        node.update(uuid=credential, network='tcp')
        security = options.pop('security', 'none')
        if security == 'tls':
            node['tls'] = True
            if 'sni' in options:
                node['servername'] = options.pop('sni')
            if 'fp' in options:
                if options['fp'] not in ('chrome', 'firefox', 'safari', 'ios', 'android', 'edge'):
                    raise ValueError
                node['client-fingerprint'] = options.pop('fp')
            if 'flow' in options:
                if options.pop('flow') != 'xtls-rprx-vision':
                    raise ValueError
                node['flow'] = 'xtls-rprx-vision'
        elif security != 'none':
            raise ValueError
    else:
        node['password'] = credential
        if 'sni' in options:
            node['sni'] = options.pop('sni')
        if 'obfs' in options:
            if options.pop('obfs') != 'salamander' or 'obfs-password' not in options:
                raise ValueError
            node.update({'obfs': 'salamander', 'obfs-password': options.pop('obfs-password')})
    if options:
        raise ValueError
    return node


def _subscription(text):
    if not re.fullmatch(r'[A-Za-z0-9+/=_\r\n-]+', text):
        return parse_proxies(text)
    try:
        encoded = text.replace('\r', '').replace('\n', '')
        if '=' not in encoded:
            encoded += '=' * (-len(encoded) % 4)
        data = base64.b64decode(encoded, altchars=b'-_', validate=True)
        if base64.b64encode(data).decode() != encoded.translate(str.maketrans('-_', '+/')):
            raise ValueError
        lines = data.decode().replace('\r\n', '\n').removesuffix('\n').split('\n')
        return _validated_nodes([_share_link(line) for line in lines])
    except ValueError:
        raise ValueError('invalid or unsupported Base64 subscription') from None


def _fetch(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise ValueError('invalid subscription URL') from None
    if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('subscription URL must be HTTP or HTTPS without embedded credentials')
    try:
        with urlopen(Request(url, headers={'User-Agent': 'mihomo'}), timeout=20) as response:
            if response.status != 200:
                raise ValueError('subscription download failed')
            data = response.read(5 * 1024 * 1024 + 1)
    except Exception:
        raise ValueError('subscription download failed') from None
    if len(data) > 5 * 1024 * 1024:
        raise ValueError('subscription is too large')
    try:
        return data.decode('utf-8')
    except UnicodeError:
        raise ValueError('subscription must be UTF-8') from None


def _update(name, url=None):
    if name == 'manual' or not _valid_name(name):
        raise ValueError('invalid subscription name')
    catalog = _catalog()
    old = catalog['subscriptions'].get(name)
    if url is None:
        if not isinstance(old, dict) or not old.get('url'):
            raise ValueError('subscription not found')
        url = old['url']
    nodes = _subscription(_fetch(url))
    removed = sorted(set(old.get('nodes', {})) - set(nodes)) if isinstance(old, dict) else []
    catalog['subscriptions'][name] = {'url': url, 'nodes': nodes}
    _write_catalog(catalog)
    return removed


def import_subscription(name, url):
    """Import or replace a named subscription, returning removed node names."""
    return _update(name, url)


def update_subscription(name):
    """Refresh a subscription using its privately stored URL."""
    return _update(name)
