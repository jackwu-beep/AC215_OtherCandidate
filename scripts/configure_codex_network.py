"""One-time project configuration; run from the user's normal Terminal.

Default is a read-only preview. --apply installs project-scoped networking and
trust entries, backing up every changed existing file. It does not launch tests,
alter DNS, disable the filesystem sandbox, or change managed permission policy.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
NETWORK_PROFILE = ROOT / 'config/codex-project-network.toml'


def section_path(header):
    data = tomllib.loads(header + '\n__ibb_section_probe__ = true\n')
    path = []
    while '__ibb_section_probe__' not in data:
        if len(data) != 1:
            raise ValueError('unsupported_config_table')
        key, data = next(iter(data.items()))
        path.append(key)
    return tuple(path)


def set_value(source, table, key, value):
    """Change one simple scalar while retaining unrelated config and comments."""
    data = tomllib.loads(source)
    target = data
    for part in table:
        target = target.get(part, {})
        if not isinstance(target, dict):
            raise ValueError('configuration_table_conflict')
    if target.get(key) == value:
        return source
    lines = source.splitlines(keepends=True)
    active, start, end = (), 0 if not table else None, len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith('[['):
            if active == table and start is not None:
                end = index
                break
            active = ('__ibb_array_table_' + str(index),)
            continue
        if stripped.startswith('[') and not stripped.startswith('[['):
            header = stripped.split(' #', 1)[0].rstrip()
            if not header.endswith(']'):
                continue
            found = section_path(header)
            if active == table and start is not None:
                end = index
                break
            active = found
            if found == table:
                start = index + 1
    assignment = key + ' = ' + json.dumps(value, ensure_ascii=False) + '\n'
    if start is None:
        header = '[' + '.'.join(json.dumps(part, ensure_ascii=False) for part in table) + ']\n'
        result = source.rstrip() + '\n\n' + header + assignment
    else:
        matches = [index for index in range(start, end)
                   if re.match(r'\s*(?:' + re.escape(key) + '|"' + re.escape(key) + '")\s*=', lines[index])]
        if key in target and not matches:
            raise ValueError('unsupported_existing_config_assignment')
        if matches:
            lines[matches[0]] = assignment
        else:
            lines.insert(end, assignment)
        result = ''.join(lines)
    verified = tomllib.loads(result)
    for part in table:
        verified = verified[part]
    if verified.get(key) != value:
        raise ValueError('configuration_edit_verification_failed')
    return result


def plan(repo, workspace, config_home):
    changes = []
    profile = tomllib.loads(NETWORK_PROFILE.read_text())
    for folder in dict.fromkeys((Path(workspace).resolve(), Path(repo).resolve())):
        path = folder / '.codex/config.toml'
        old = path.read_text() if path.exists() else ''
        parsed = tomllib.loads(old)
        if parsed.get('default_permissions'):
            raise ValueError('existing_permission_profile_requires_manual_merge')
        new = old
        for table, key, value in (((), 'approval_policy', profile['approval_policy']),
                                  ((), 'sandbox_mode', profile['sandbox_mode']),
                                  (('sandbox_workspace_write',), 'network_access', profile['sandbox_workspace_write']['network_access'])):
            new = set_value(new, table, key, value)
        changes.append((path, old, new))
    global_path = Path(config_home) / 'config.toml'
    old = global_path.read_text() if global_path.exists() else ''
    new = old
    for folder in dict.fromkeys((str(Path(workspace).resolve()), str(Path(repo).resolve()))):
        new = set_value(new, ('projects', folder), 'trust_level', 'trusted')
    changes.append((global_path, old, new))
    return changes


def install(changes):
    # Recheck the complete plan before touching any configuration file.
    for path, old, new in changes:
        current = path.read_text() if path.exists() else ''
        if current != old:
            raise ValueError('config_changed_since_preview')
        tomllib.loads(new)
    written = []
    for path, old, new in changes:
        if old == new:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        if path.exists():
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            backup = path.with_name(path.name + '.ibb-backup-' + stamp)
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as out:
                out.write(old)
        fd, name = tempfile.mkstemp(prefix='.ibb-config-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as out:
                out.write(new)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(name, 0o600)
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        written.append({'path': str(path), 'backup': str(backup) if backup else None})
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        changes = plan(ROOT, ROOT.parent, Path.home() / '.codex')
        report = {'status': 'preview', 'project_network_access': True,
            'sandbox_mode': 'workspace-write', 'approval_policy': 'on-request',
            'configuration_files': [{'path': str(path), 'will_change': old != new} for path, old, new in changes],
            'active_session_permissions_changed': False,
            'target_environment': 'Codex local tasks that load project config; current ChatGPT Work permissions are separate',
            'next_step': 'Have the host apply an allowed networking policy to the execution task. These config files cannot change the current ChatGPT Work sandbox. Verify effective networking before running acceptance; managed requirements can override local config.'}
        if args.apply:
            report['written'] = install(changes)
            report['status'] = 'installed_reload_required'
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError) as error:
        print(json.dumps({'status': 'failed', 'reason_code':type(error).__name__}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
