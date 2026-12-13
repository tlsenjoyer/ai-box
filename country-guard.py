#!/usr/bin/env python3
"""Renew a kernel-enforced country lease; never extend it on lookup failures."""
import ipaddress
import os
from pathlib import Path
import subprocess
import time
import sys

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


def lookup_country():
    try:
        result = subprocess.run(
            ['setpriv', '--reuid=65532', '--regid=65532', '--clear-groups',
             '--bounding-set=-all', 'curl',
             '--noproxy', '*', '--silent', '--fail', '--max-time', '10',
             '--max-filesize', '4096', 'https://1.1.1.1/cdn-cgi/trace'],
            capture_output=True, timeout=12, check=True)
        fields = dict(line.split('=', 1) for line in result.stdout.decode().splitlines() if '=' in line)
        ipaddress.IPv4Address(fields['ip'])
        country = expected_country(fields['loc'])
        if not country:
            raise ValueError('unknown country')
    except (subprocess.SubprocessError, ValueError, KeyError, UnicodeError):
        country = None
    return country


def main():
    expected = expected_country(os.environ.get('EXPECTED_EXIT_COUNTRY', ''))
    if not expected:
        nft('add element inet ai_guard country_allowed { tcp }\n')
        while True:
            time.sleep(3600)
    deadline = 0
    time.sleep(1)
    next_check = 0
    while True:
        now = time.monotonic()
        if now >= next_check:
            next_check = now + INTERVAL
            country = lookup_country()
            if country == expected:
                nft('flush set inet ai_guard country_allowed\n'
                    f'add element inet ai_guard country_allowed {{ tcp timeout {LIFETIME}s }}\n')
                deadline = time.monotonic() + LIFETIME
            elif country is not None:
                deadline = 0
        if time.monotonic() >= deadline:
            nft('flush set inet ai_guard country_allowed\n')
            # Terminate existing SOCKS transports as well as blocking future TUN packets.
            host, port, protocol = Path('/run/proxy-address').read_text().split()
            subprocess.run(['ss', '-K', '-u' if protocol == 'udp' else '-t', 'dst', host, 'dport', '=', port],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)


if __name__ == '__main__':
    if sys.argv[1:] == ["--validate"]:
        expected_country(os.environ.get("EXPECTED_EXIT_COUNTRY", ""))
    elif sys.argv[1:] == ['--check']:
        sys.exit(lookup_country() != expected_country(os.environ['EXPECTED_EXIT_COUNTRY']))
    else:
        main()
