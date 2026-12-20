#!/usr/bin/env python3
"""Offline checks of ai-box-apt: name checks, the docker exec call, and recording only successful installs."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
CID = 'c' * 64


def load():
    spec = importlib.util.spec_from_file_location('ai_box_apt', ROOT / 'ai-box-apt.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Apt(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp))
        self.list = self.tmp / 'apt.txt'
        self.list.write_text('# comment\nlibpq-dev  # inline\n')
        self.calls = self.tmp / 'calls'
        bin_dir = self.tmp / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'docker').write_text('#!/bin/sh\necho "$*" >> "$CALLS"\nexit "${DOCKER_CODE:-0}"\n')
        (bin_dir / 'docker').chmod(0o755)
        mountinfo = self.tmp / 'mountinfo'
        mountinfo.write_text(f'1 2 0:1 /var/lib/docker/containers/{CID}/hostname /etc/hostname rw\n')
        env = {'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'CALLS': str(self.calls), 'DOCKER_CODE': '0'}
        patcher = unittest.mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.apt = load()
        self.apt.LIST = self.list
        real = self.apt.container_id
        self.apt.container_id = lambda: real(mountinfo)

    def run_main(self, *argv):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = self.apt.main(list(argv))
            except SystemExit as exit:
                code = exit.code
        return code, err.getvalue()

    def test_install_execs_privileged_root_into_own_container_and_records(self):
        code, _ = self.run_main('ai-box-apt', 'install', 'libgdal-dev', 'libpq-dev', 'libgdal-dev')
        self.assertEqual(code, 0)
        call = self.calls.read_text()
        self.assertTrue(call.startswith(f'exec --privileged -u root -e DEBIAN_FRONTEND=noninteractive {CID} sh -c '))
        self.assertTrue(call.rstrip().endswith('sh libgdal-dev libpq-dev libgdal-dev'))
        self.assertEqual(self.apt.recorded(), ['libpq-dev', 'libgdal-dev'])

    def test_failed_install_records_nothing(self):
        os.environ['DOCKER_CODE'] = '100'
        before = self.list.read_text()
        code, err = self.run_main('ai-box-apt', 'install', 'no-such-package')
        self.assertEqual(code, 100)
        self.assertIn('nothing recorded', err)
        self.assertEqual(self.list.read_text(), before)

    def test_rejects_non_package_names_before_docker(self):
        for name in ('-o', 'APT', 'a;rm', 'x', 'pkg=1.0', '../x'):
            code, err = self.run_main('ai-box-apt', 'install', name)
            self.assertIn('not a Debian package name', str(code) + err, name)
        self.assertFalse(self.calls.exists())

    def test_sudo_routes_apt_install_and_refuses_the_rest(self):
        code, _ = self.run_main('/usr/local/bin/sudo', '-E', 'apt-get', 'install', '-y', '--no-install-recommends', 'tesseract-ocr')
        self.assertEqual(code, 0)
        self.assertIn(' sh tesseract-ocr', self.calls.read_text())
        self.assertIn('tesseract-ocr', self.apt.recorded())
        for argv in (('sudo', 'rm', '-rf', '/'), ('sudo', 'apt-get', 'remove', 'git'), ('sudo',)):
            code, err = self.run_main(*argv)
            self.assertEqual(code, 1)
            self.assertIn('ai-box-apt install', err)
        self.assertEqual(self.calls.read_text().count('\n'), 1)

    def test_unwritable_list_still_succeeds_for_the_session(self):
        self.apt.LIST = self.tmp / 'missing-dir' / 'apt.txt'
        code, err = self.run_main('ai-box-apt', 'install', 'jq')
        self.assertEqual(code, 0)
        self.assertIn('this session only', err)

    def test_image_build_reads_the_same_list(self):
        dockerfile = (ROOT / 'Dockerfile.agent').read_text()
        self.assertIn('COPY packages/apt.txt ', dockerfile)
        self.assertIn('!packages/apt.txt', (ROOT / '.dockerignore').read_text())
        self.assertIn('./packages:/etc/ai-box/packages', (ROOT / 'docker-compose.yml').read_text())


if __name__ == '__main__':
    unittest.main()
