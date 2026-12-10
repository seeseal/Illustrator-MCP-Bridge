"""Compile transport constants for Python, TypeScript and ES3; --check is read-only."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'illustrator_mcp/schemas/transport.json'


def render(source):
    """Render only shared protocol constants; role-specific budgets stay local."""
    if set(source) != {'frames', 'fileHandoff'}:
        raise ValueError('Unexpected transport source fields')
    handoff = source['fileHandoff']
    if not isinstance(handoff, dict) or set(handoff) != {'capability', 'version', 'maxBytes'}:
        raise ValueError('Unexpected fileHandoff fields')
    if not isinstance(handoff['capability'], str) or not handoff['capability']:
        raise ValueError('fileHandoff.capability must be a nonempty string')
    for key in ('version', 'maxBytes'):
        if type(handoff[key]) is not int or handoff[key] <= 0:
            raise ValueError(f'fileHandoff.{key} must be a positive integer')
    frames = source['frames']
    if set(frames) != {'complete', 'progress', 'ack', 'heartbeat'}:
        raise ValueError('Unexpected frame names')
    if any(not isinstance(value, str) or not value for value in frames.values()):
        raise ValueError('Frame names must be nonempty strings')
    if len(set(frames.values())) != len(frames):
        raise ValueError('Frame names must be distinct')
    js = json.dumps(source, indent=2, ensure_ascii=True)
    constants = {
        **{'FRAME_' + key.upper(): value for key, value in frames.items()},
        'FILE_CAPABILITY': handoff['capability'], 'FILE_VERSION': handoff['version'],
        'FILE_MAX_BYTES': handoff['maxBytes'],
    }
    header = 'Generated from illustrator_mcp/schemas/transport.json; do not edit.'
    python = f'"""{header}"""\n\n' + '\n'.join(f'{key} = {value!r}' for key, value in constants.items()) + '\n'
    return {
        ROOT / 'illustrator_mcp/bridge/transport_constants.py': python,
        ROOT / 'cep-extension/src/transport/constants.ts': f'// {header}\nexport const TRANSPORT = {js} as const;\n',
        ROOT / 'cep-extension/jsx/transport_constants.jsx': f'// {header}\nvar MCP_TRANSPORT = {js};\n',
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    outputs = render(json.loads(SOURCE.read_text(encoding='utf-8')))
    stale = []
    for path, content in outputs.items():
        if args.check:
            if not path.is_file() or path.read_text(encoding='utf-8') != content:
                stale.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8', newline='\n')
    if stale:
        print('FAIL: stale transport artifacts: ' + ', '.join(stale))
        print('Run: python -m illustrator_mcp.tools.compile_transport')
        return 1
    print('OK: transport artifacts match' if args.check else 'Generated transport constants for Python, TypeScript and ES3')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
