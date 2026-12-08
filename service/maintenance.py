"""Register and execute backup commands without opening the live service."""
import argparse
import sqlite3

from .errors import ServiceError
from .snapshot import create
from .snapshot_report import inspect


def digest_arg(value):
    normalized = value.lower()
    if len(normalized) != 64 or any(character not in '0123456789abcdef' for character in normalized):
        raise argparse.ArgumentTypeError('Use a full 64-character SHA-256 digest')
    return normalized


def register(commands):
    backup = commands.add_parser('snapshot', help='Write a consistent SQLite backup to a new file')
    backup.add_argument('target', help='New snapshot file within an existing directory')
    verify = commands.add_parser('inspect-snapshot', help='Verify a backup and report table row counts')
    verify.add_argument('file', help='Path to a standalone snapshot')
    verify.add_argument('--sha256', type=digest_arg, help='Expected SHA-256')


def execute(args):
    try:
        if args.command == 'snapshot':
            return inspect(create(args.db, args.target))
        if args.command == 'inspect-snapshot':
            return inspect(args.file, expected_digest=args.sha256)
    except FileExistsError as exc:
        raise ServiceError(409, 'snapshot_exists', str(exc)) from exc
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise ServiceError(422, 'snapshot_unavailable', str(exc)) from exc
    raise ValueError('Unknown maintenance command')
