from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import shutil
import stat
import uuid


SESSION_LIMIT = 3


def linked(path):
    attributes = path.lstat()
    return stat.S_ISLNK(attributes.st_mode) or bool(
        getattr(attributes, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def job_directory(root, value):
    root = root.resolve()
    path = Path(value).absolute()
    if path.parent != root or uuid.UUID(path.name).hex != path.name:
        raise RuntimeError(f'Unsafe Douyin job directory: {path}')
    if os.path.lexists(path) and (linked(path) or path.resolve() != path):
        raise RuntimeError(f'Linked Douyin job directory refused: {path}')
    return path


def check_tree(directory):
    if linked(directory):
        raise RuntimeError(f'Linked Douyin directory refused: {directory}')
    for parent, directories, filenames in os.walk(directory, followlinks=False):
        for name in directories + filenames:
            path = Path(parent) / name
            if linked(path):
                raise RuntimeError(f'Linked Douyin artifact refused: {path}')


@contextmanager
def session_lock(root, session_id):
    session_id = uuid.UUID(session_id).hex
    locks = root.resolve() / '.locks'
    locks.mkdir(exist_ok=True)
    if linked(locks):
        raise RuntimeError('Linked Douyin lock directory refused.')
    path = locks / (session_id + '.lock')
    if os.path.lexists(path) and linked(path):
        raise RuntimeError('Linked Douyin lock file refused.')
    handle = path.open('a+b')
    acquired = False
    try:
        if not path.stat().st_size:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError:
            pass
        yield acquired
    finally:
        if acquired:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def create_job(root, session_id=None):
    directory = root / uuid.uuid4().hex
    directory.mkdir(parents=True, exist_ok=False)
    if session_id is not None:
        (directory / 'owner.json').write_text(
            json.dumps(dict(session_id=uuid.UUID(session_id).hex)), encoding='utf-8')
    return directory


def remove_local_videos(root, directory):
    directory = job_directory(root, directory)
    check_tree(directory)
    failures = []
    for name in ('original.mp4', 'cleaned.mp4'):
        try:
            (directory / name).unlink(missing_ok=True)
        except OSError as error:
            failures.append(f'{directory / name}: {error}')
    if failures:
        raise RuntimeError('; '.join(failures))


def creation_time(saved, directory):
    value = saved['created_at'] if 'created_at' in saved else (directory / 'session.json').stat().st_mtime
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise RuntimeError('Invalid Douyin session creation timestamp.')
    return value


def prune_sessions(root, emit):
    root = root.resolve()
    sessions, artifacts, owners = {}, {}, {}
    unsafe = set()
    ok = True
    try:
        directories = list(root.iterdir())
    except OSError as error:
        emit('log', message=f'Douyin retention: cannot list session folders: {error}')
        return False
    for directory in directories:
        if directory.name.startswith('.'):
            continue
        try:
            directory = job_directory(root, directory)
            if not directory.is_dir():
                continue
            session_file = directory / 'session.json'
            if session_file.is_file():
                if linked(session_file):
                    raise RuntimeError('Linked session manifest refused.')
                saved = json.loads(session_file.read_text(encoding='utf-8'))
                if saved.get('session_id') != directory.name or not isinstance(saved.get('jobs'), list):
                    raise RuntimeError('Invalid session manifest.')
                sessions[directory.name] = (creation_time(saved, directory), directory, saved)
                check_tree(directory)
            else:
                owner_file = directory / 'owner.json'
                if owner_file.is_file():
                    if linked(owner_file):
                        raise RuntimeError('Linked artifact owner manifest refused.')
                    owner = uuid.UUID(json.loads(owner_file.read_text(encoding='utf-8'))['session_id']).hex
                    owners.setdefault(directory.name, set()).add(owner)
                check_tree(directory)
                artifacts[directory.name] = directory
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            if directory.name in sessions:
                unsafe.add(directory.name)
            unsafe.update(owners.get(directory.name, set()))
            emit('log', message=f'Douyin retention: folder kept for safety: {directory}: {error}')
    for session_id, (created, directory, saved) in sessions.items():
        try:
            for job in saved['jobs']:
                if job.get('job_directory'):
                    artifact = job_directory(root, job['job_directory'])
                    if artifact.name in sessions:
                        raise RuntimeError('Job artifact references a session directory.')
                    if artifact.exists() and artifact.name not in artifacts:
                        raise RuntimeError('Job artifact failed safety inspection.')
                    owners.setdefault(artifact.name, set()).add(session_id)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as error:
            unsafe.add(session_id)
            emit('log', message=f'Douyin retention: unsafe session references kept: {session_id}: {error}')
    newest = sorted(sessions, key=lambda key: (sessions[key][0], key), reverse=True)[:SESSION_LIMIT]
    for session_id in sorted(set(sessions) - set(newest)):
        if session_id in unsafe:
            ok = False
            continue
        try:
            with session_lock(root, session_id) as acquired:
                if not acquired:
                    emit('log', message=f'Douyin retention: active session kept: {session_id}; limit temporarily exceeded.')
                    continue
                associated = [artifacts[key] for key, values in owners.items()
                              if session_id in values and key in artifacts]
                if any(owners[artifact.name] != {session_id} for artifact in associated):
                    raise RuntimeError('Job artifacts have conflicting session owners.')
                targets = associated + [sessions[session_id][1]]
                for target in targets:
                    job_directory(root, target)
                    check_tree(target)
                for target in targets:
                    shutil.rmtree(target)
                emit('log', message=f'Douyin retention: removed expired session {session_id} and {len(associated)} job folders.')
        except (OSError, RuntimeError, ValueError) as error:
            ok = False
            emit('log', message=f'Douyin retention failed for {session_id}: {error}')
    unidentified = set(artifacts) - set(owners)
    if unidentified:
        emit('log', message=f'Douyin retention: {len(unidentified)} legacy job folders have no identifiable session; kept for safety.')
    return ok
