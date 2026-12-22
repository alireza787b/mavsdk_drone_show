"""Provision the runtime-writable target of the installed node settings binding."""
from pathlib import Path
import os
import pwd
import stat
import tempfile

from src.settings.env_files import locked_env_target, read_env_text, resolve_env_target


def _runtime_writable(target, uid):
    account, parent = target.stat(), target.parent.stat()
    return account.st_uid == uid and parent.st_uid == uid and parent.st_mode & 0o300 == 0o300


def prepare_node_env(path, home, *, uid, gid):
    """Keep the public binding stable while allowing its existing atomic API writer."""
    path, home = Path(path), Path(home)
    if not path.is_absolute() or not home.is_absolute() or not path.is_file():
        raise ValueError('Prepare an existing absolute node settings file and runtime home')
    with locked_env_target(path) as previous:
        text = read_env_text(previous)
        if _runtime_writable(previous, uid):
            return previous
        for directory in (home / '.config', home / '.config/mds'):
            if not directory.exists():
                directory.mkdir(mode=0o700)
                os.chown(directory, uid, gid)
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, uid)
                    or info.st_mode & 0o022):
                raise ValueError('Node settings require a private, non-redirected runtime directory')
        directory = home / '.config/mds'
        os.chown(directory, uid, gid)
        os.chmod(directory, 0o700)
        target = directory / 'local.env'
        if os.path.lexists(target):
            info = target.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                    or read_env_text(target) != text):
                raise ValueError('Runtime node settings already exist with different contents; reconcile them first')
        else:
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(text.encode('utf-8'))
                os.fchown(stream.fileno(), uid, gid)
                os.fchmod(stream.fileno(), 0o600)
                stream.flush()
                os.fsync(stream.fileno())
        # Publish only after a complete private copy exists. An interrupted attempt
        # can reuse that exact copy; a divergent one is never overwritten.
        descriptor, name = tempfile.mkstemp(prefix='.node-settings-binding-', dir=path.parent)
        os.close(descriptor)
        temporary = Path(name)
        try:
            temporary.unlink()
            temporary.symlink_to(target)
            if resolve_env_target(path) != previous or read_env_text(previous) != text:
                raise ValueError('Node settings changed while preparing their runtime binding')
            os.replace(temporary, path)
            for parent in (target.parent, path.parent):
                descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        finally:
            temporary.unlink(missing_ok=True)
        return target


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--path', required=True)
    parser.add_argument('--home', required=True)
    parser.add_argument('--user', required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run node settings provisioning with sudo')
    account = pwd.getpwnam(args.user)
    if account.pw_uid == 0:
        parser.error('The node runtime account must be unprivileged')
    try:
        prepare_node_env(args.path, args.home, uid=account.pw_uid, gid=account.pw_gid)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Node settings preparation failed: {exc}\n')
    print('Node settings ready')


if __name__ == '__main__':
    main()
