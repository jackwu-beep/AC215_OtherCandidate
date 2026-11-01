"""Read local configuration without executing shell syntax or exposing secrets."""
import os
from pathlib import Path
import re

ROOT = next((parent for parent in Path(__file__).resolve().parents
             if (parent / 'compose.yaml').is_file()), Path.cwd())


def read_env_file(path):
    path = Path(path)
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text().splitlines():
        match = re.fullmatch(r'\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)', line)
        if not match:
            continue
        key, value = match[1], match[2].strip()
        if value[:1] in ('"', "'"):
            quote = value[0]
            end = value.find(quote, 1)
            if end < 0 or value[end + 1:].strip() and not value[end + 1:].lstrip().startswith('#'):
                raise ValueError('invalid_env_quoted_value:' + key)
            value = value[1:end]
        else:
            value = value.split(' #', 1)[0].rstrip()
        values[key] = value
    if values.get('GOOGLE_APPLICATION_CREDENTIALS'):
        credential = Path(os.path.expandvars(values['GOOGLE_APPLICATION_CREDENTIALS'])).expanduser()
        values['GOOGLE_APPLICATION_CREDENTIALS'] = str(credential if credential.is_absolute() else path.parent / credential)
    return values


def runtime_env():
    # Explicit process values, including an empty/offline override, win.
    return {**read_env_file(os.getenv('IBB_ENV_FILE') or ROOT / '.env'), **os.environ}
