#!/usr/bin/env python3
"""Copy resumable project transcripts, never host account configuration."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import uuid


def project_path(value):
    if not isinstance(value, str):
        raise ValueError('invalid session project path')
    if value.startswith('\\\\wsl.localhost\\') or value.startswith('\\\\wsl$\\'):
        fields = value.split('\\')
        return '/' + '/'.join(fields[4:])
    return value


def transcript(path, project):
    raw = path.read_bytes()
    rows = []
    first_cwd = None
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError('invalid transcript record')
        rows.append(row)
        if first_cwd is None and row.get('cwd'):
            first_cwd = project_path(row['cwd'])
            if first_cwd != project:
                return None
    if not raw.endswith(b'\n'):
        raise ValueError('incomplete transcript')
    if first_cwd is None:
        return None
    if not any(row.get('type') == 'assistant' for row in rows):
        raise ValueError('no assistant context')
    for row in rows:
        if 'cwd' in row:
            row['cwd'] = project_path(row['cwd'])
    return ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows)


def prepare(destination, project, roots):
    target = Path(destination)
    target.mkdir()
    for root in roots:
        for path in Path(root).glob('*/*.jsonl'):
            try:
                if path.is_symlink() or path.parent.is_symlink():
                    raise ValueError('symlink in session data')
                session = str(uuid.UUID(path.stem))
                content = transcript(path, project)
                if content is None:
                    continue
                bundle = target / session
                if bundle.exists():
                    raise ValueError('ambiguous session source')
                bundle.mkdir()
                (bundle / 'transcript.jsonl').write_text(content)
                children = path.with_suffix('') / 'subagents'
                if children.is_symlink() or path.with_suffix('').is_symlink():
                    raise ValueError('symlink at subagent boundary')
                if children.exists():
                    for child in children.rglob('*'):
                        if child.is_symlink():
                            raise ValueError('symlink in session data')
                        if child.is_file():
                            data = child.read_bytes()
                            if child.suffix == '.jsonl':
                                if not data.endswith(b'\n'):
                                    raise ValueError('incomplete subagent transcript')
                                for line in data.splitlines():
                                    json.loads(line)
                    shutil.copytree(children, bundle / 'subagents')
                    for copied in (bundle / 'subagents').rglob('*.jsonl'):
                        records = [json.loads(line) for line in copied.read_text().splitlines() if line.strip()]
                        for record in records:
                            if record.get('cwd'):
                                record['cwd'] = project_path(record['cwd'])
                        copied.write_text(''.join(json.dumps(record) + '\n' for record in records))
                history = Path(root).parent / 'file-history' / session
                if history.exists():
                    if history.parent.is_symlink() or history.is_symlink() or any(p.is_symlink() for p in history.rglob('*')):
                        raise ValueError('symlink in history')
                    shutil.copytree(history, bundle / 'file-history')
            except (ValueError, OSError):
                raise SystemExit('Session import rejected incomplete, unsupported or ambiguous data') from None


def install(source, project, home):
    key = re.sub(r'[^a-zA-Z0-9]', '-', project)
    destination = Path(home) / '.claude/projects' / key
    destination.mkdir(parents=True, exist_ok=True)
    with (destination / '.import.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for source_bundle in Path(source).iterdir():
            session = str(uuid.UUID(source_bundle.name))
            transcript_path = destination / (session + '.jsonl')
            if transcript_path.exists():
                continue
            imports = destination / '.imports'
            imports.mkdir(exist_ok=True)
            bundle = imports / session
            if not bundle.exists():
                scratch = Path(tempfile.mkdtemp(prefix='.pending-', dir=imports))
                try:
                    shutil.copytree(source_bundle, scratch, dirs_exist_ok=True)
                    os.rename(scratch, bundle)
                finally:
                    if scratch.exists():
                        shutil.rmtree(scratch)
            children = bundle / 'subagents'
            if children.exists():
                associated = destination / session
                associated.mkdir(exist_ok=True)
                link = associated / 'subagents'
                if not link.is_symlink():
                    link.symlink_to(children)
                elif link.resolve() != children.resolve():
                    raise SystemExit('Refusing to overwrite existing session data')
            history = bundle / 'file-history'
            if history.exists():
                history_root = Path(home) / '.claude/file-history'
                history_root.mkdir(exist_ok=True)
                history_link = history_root / session
                if not history_link.exists():
                    history_link.symlink_to(history)
                elif not history_link.is_symlink() or history_link.resolve() != history.resolve():
                    raise SystemExit('Refusing to overwrite file history')
            # Commit the transcript last; an interrupted copy never appears resumable.
            os.link(bundle / 'transcript.jsonl', transcript_path)


if __name__ == '__main__':
    if sys.argv[1] == '--prepare':
        prepare(sys.argv[2], sys.argv[3], sys.argv[4:])
    else:
        install(sys.argv[2], os.getcwd(), os.environ['HOME'])
