#!/usr/bin/env python3
"""Renew a kernel-enforced country lease; never extend it on lookup failures."""
import ipaddress
import json
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import time
import sys

from timezone_guard import countries_for, timezones_match, validate_tz

INTERVAL = 30
LIFETIME = 90


def expected_country(value):
    # ISO 3166-1 alpha-2, including territories; no private/user-assigned codes.
    codes = '''AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW'''.split()
    if value and value not in codes:
        raise ValueError('EXPECTED_EXIT_COUNTRY must be an uppercase ISO alpha-2 code')
    return value


def nft(script):
    subprocess.run(['nft', '-f', '-'], input=script, text=True, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def probe(url, *options):
    result = subprocess.run(
        ['setpriv', '--reuid=65532', '--regid=65532', '--clear-groups',
         '--bounding-set=-all', 'curl', '--disable', '--noproxy', '*', '--silent',
         '--fail', '--max-time', '10', '--max-filesize', '8192', '--write-out', '%{stderr}%{http_code}', *options, url],
        capture_output=True, timeout=12, check=True)
    if not 200 <= int(result.stderr) < 300:
        raise ValueError('unsuccessful HTTP probe')
    return result.stdout


LOOKUP_ERRORS = (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, RecursionError)


def lookup_country():
    try:
        trace = probe('https://1.1.1.1/cdn-cgi/trace').decode()
        fields = dict(line.split('=', 1) for line in trace.splitlines() if '=' in line)
        return str(ipaddress.IPv4Address(fields['ip'])), expected_country(fields.get('loc', ''))
    except LOOKUP_ERRORS:
        return None, None


def provider(host, path, country_key, ip):
    dns = json.loads(probe(f'https://1.1.1.1/dns-query?name={host}&type=A',
                           '-H', 'accept: application/dns-json'))
    for answer in dns['Answer']:
        if answer['type'] == 1:
            address = ipaddress.IPv4Address(answer['data'])
            break
    else:
        raise ValueError
    data = json.loads(probe(f'https://{host}/{path}', '--resolve', f'{host}:443:{address}'))
    zone, country = data['timezone'], expected_country(data[country_key])
    if data['ip'] != ip or country not in countries_for(zone):
        raise ValueError
    return zone, country


@lru_cache(maxsize=256)
def resolve_geoip(ip):
    # lru_cache only stores successful returns, so a failed poll is always retried.
    try:
        return provider('ipinfo.io', 'json', 'country', ip)
    except LOOKUP_ERRORS:
        return provider('get.geojs.io', 'v1/ip/geo.json', 'country_code', ip)


def lookup_geoip(ip):
    try:
        return resolve_geoip(ip)
    except LOOKUP_ERRORS:
        return None


def exit_country():
    ip, country = lookup_country()
    if ip and not country:
        geo = lookup_geoip(ip)
        if geo:
            country = geo[1]
    return ip, country


def check_timezone(ip, country, configured_tz):
    geo = lookup_geoip(ip) if country else None
    if not geo:
        return None, ''
    detected, _ = geo
    if timezones_match(configured_tz, country, detected):
        return True, ''
    return False, f'Timezone-Detail: configured={configured_tz or "unset"} detected={detected} country={country}'


def country_detail(expected_code, country):
    return f'Country-Detail: configured={expected_code} detected={country}'


def close_tunnel():
    nft('flush set inet ai_guard country_allowed\n')
    host, port, protocol = Path('/run/proxy-address').read_text().split()
    subprocess.run(['ss', '-K', '-u' if protocol == 'udp' else '-t', 'dst', host, 'dport', '=', port],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def guard(expected_code, configured_tz):
    deadline = 0
    last_detail = ''
    time.sleep(1)
    next_check = 0
    while True:
        now = time.monotonic()
        if now >= next_check:
            next_check = now + INTERVAL
            ip, country = exit_country()
            if country and expected_code and country != expected_code:
                matched, detail = False, country_detail(expected_code, country)
            else:
                wrong_country = country and configured_tz and country not in countries_for(configured_tz)
                if wrong_country:
                    # Close before waiting for GeoIP to provide the mismatch detail.
                    close_tunnel()
                    deadline = 0
                matched, detail = check_timezone(ip, country, configured_tz)
                if wrong_country and not detail:
                    matched = False
                    detail = f'Timezone-Detail: configured={configured_tz} detected=unknown country={country}'
            if matched and deadline and time.monotonic() >= deadline:
                # The kernel lease expired during the HTTPS requests.
                close_tunnel()
            if matched:
                nft('flush set inet ai_guard country_allowed\n'
                    f'add element inet ai_guard country_allowed {{ tcp timeout {LIFETIME}s }}\n')
                deadline = time.monotonic() + LIFETIME
                last_detail = ''
            elif matched is False:
                deadline = 0
                if detail != last_detail:
                    print(detail, file=sys.stderr, flush=True)
                    last_detail = detail
        if time.monotonic() >= deadline:
            close_tunnel()
            deadline = 0
        time.sleep(1)


def main():
    expected_code = expected_country(os.environ.get('EXPECTED_EXIT_COUNTRY', ''))
    configured_tz = os.environ.get('EXPECTED_TZ', '')
    if configured_tz:
        validate_tz(configured_tz)
    if not sys.argv[1:]:
        return guard(expected_code, configured_tz)
    mode = sys.argv[1]
    if mode == '--validate':
        return 0
    ip, country = exit_country()
    if mode == '--check':
        return int(not country or country != expected_code)
    if expected_code:
        if mode == '--check-tz':
            print('Country: ok' if country == expected_code else 'Country: failed')
        if country != expected_code:
            if country:
                print(country_detail(expected_code, country))
            return 1
    if mode == '--detect-tz':
        geo = lookup_geoip(ip) if country else None
        if not geo or geo[1] != country:
            return 1
        print(f'Detected-Timezone: {geo[0]}\nDetected-Country: {country}')
        return 0
    matched, detail = check_timezone(ip, country, configured_tz)
    print('Timezone: ok' if matched else 'Timezone: failed')
    if detail:
        print(detail)
    return 0 if matched else 1


if __name__ == '__main__':
    sys.exit(main())
