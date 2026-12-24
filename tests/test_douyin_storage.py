import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import uuid

import douyin_storage as storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.emit = mock.Mock()

    def session(self, created, legacy=False, jobs=None):
        session_id = uuid.uuid4().hex
        directory = self.root / session_id
        directory.mkdir()
        saved = dict(session_id=session_id, jobs=jobs or [])
        if not legacy:
            saved['created_at'] = created
        path = directory / 'session.json'
        path.write_text(json.dumps(saved), encoding='utf-8')
        os.utime(path, (created, created))
        return directory

    def test_zero_to_three_sessions_are_kept(self):
        self.assertTrue(storage.prune_sessions(self.root, self.emit))
        for count in range(1, 4):
            self.session(count)
            self.assertTrue(storage.prune_sessions(self.root, self.emit))
            self.assertEqual(len(list(self.root.glob('*/session.json'))), count)

    def test_only_newest_three_sessions_and_owned_artifacts_remain(self):
        sessions = [self.session(created) for created in range(5)]
        artifacts = [storage.create_job(self.root, session.name) for session in sessions]
        for directory in artifacts:
            (directory / 'original.mp4').write_bytes(b'video')
        self.assertTrue(storage.prune_sessions(self.root, self.emit))
        self.assertEqual([session.exists() for session in sessions], [False, False, True, True, True])
        self.assertEqual([artifact.exists() for artifact in artifacts], [False, False, True, True, True])

    def test_legacy_job_references_are_removed_with_stopped_session(self):
        artifact = storage.create_job(self.root)
        stopped = self.session(1, legacy=True, jobs=[dict(status='Skipped', resume_eligible=True,
                                                       job_directory=str(artifact))])
        for created in (2, 3, 4):
            self.session(created)
        self.assertTrue(storage.prune_sessions(self.root, self.emit))
        self.assertFalse(stopped.exists())
        self.assertFalse(artifact.exists())

    def test_resume_modification_time_does_not_refresh_creation_order(self):
        oldest = self.session(1)
        os.utime(oldest / 'session.json', (1000, 1000))
        for created in (2, 3, 4):
            self.session(created)
        self.assertTrue(storage.prune_sessions(self.root, self.emit))
        self.assertFalse(oldest.exists())

    def test_active_old_session_and_artifacts_survive_until_lock_released(self):
        oldest = self.session(1)
        artifact = storage.create_job(self.root, oldest.name)
        for created in (2, 3, 4):
            self.session(created)
        with storage.session_lock(self.root, oldest.name) as acquired:
            self.assertTrue(acquired)
            self.assertTrue(storage.prune_sessions(self.root, self.emit))
            self.assertTrue(oldest.exists())
            self.assertTrue(artifact.exists())
        self.assertTrue(storage.prune_sessions(self.root, self.emit))
        self.assertFalse(oldest.exists())
        self.assertFalse(artifact.exists())

    def test_same_session_lock_cannot_be_acquired_twice(self):
        session = self.session(1)
        with storage.session_lock(self.root, session.name) as first:
            with storage.session_lock(self.root, session.name) as second:
                self.assertTrue(first)
                self.assertFalse(second)
        with storage.session_lock(self.root, session.name) as acquired:
            self.assertTrue(acquired)

    def test_owner_manifest_exists_before_processing(self):
        session = self.session(1)
        artifact = storage.create_job(self.root, session.name)
        self.assertEqual(json.loads((artifact / 'owner.json').read_text()), dict(session_id=session.name))

    def test_unidentifiable_legacy_artifacts_remain(self):
        artifact = storage.create_job(self.root)
        for created in range(5):
            self.session(created)
        self.assertTrue(storage.prune_sessions(self.root, self.emit))
        self.assertTrue(artifact.exists())
        self.assertTrue(any('no identifiable session' in call.kwargs['message'] for call in self.emit.call_args_list))

    def test_outside_reference_never_deleted(self):
        outside = self.root.parent / uuid.uuid4().hex
        oldest = self.session(1, jobs=[dict(job_directory=str(outside))])
        for created in (2, 3, 4):
            self.session(created)
        with mock.patch('douyin_storage.shutil.rmtree') as remove:
            self.assertFalse(storage.prune_sessions(self.root, self.emit))
        remove.assert_not_called()
        self.assertTrue(oldest.exists())

    def test_conflicting_artifact_owners_preserve_both_sessions(self):
        oldest = self.session(1)
        artifact = storage.create_job(self.root, oldest.name)
        self.session(2, jobs=[dict(job_directory=str(artifact))])
        self.session(3)
        self.session(4)
        self.assertFalse(storage.prune_sessions(self.root, self.emit))
        self.assertTrue(oldest.exists())
        self.assertTrue(artifact.exists())

    def test_nested_link_is_refused_before_recursive_delete(self):
        oldest = self.session(1)
        artifact = storage.create_job(self.root, oldest.name)
        child = artifact / 'linked'
        child.mkdir()
        for created in (2, 3, 4):
            self.session(created)
        original = storage.linked
        with mock.patch('douyin_storage.linked', side_effect=lambda path: path == child or original(path)), \
                mock.patch('douyin_storage.shutil.rmtree') as remove:
            self.assertFalse(storage.prune_sessions(self.root, self.emit))
        remove.assert_not_called()
        self.assertTrue(artifact.exists())

    def test_retention_deletion_failure_is_reported(self):
        oldest = self.session(1)
        for created in (2, 3, 4):
            self.session(created)
        with mock.patch('douyin_storage.shutil.rmtree', side_effect=PermissionError('denied')):
            self.assertFalse(storage.prune_sessions(self.root, self.emit))
        self.assertTrue(oldest.exists())

    def test_unreadable_session_root_is_reported(self):
        with mock.patch.object(Path, 'iterdir', side_effect=PermissionError('denied')):
            self.assertFalse(storage.prune_sessions(self.root, self.emit))

    def test_legacy_creation_time_uses_session_file_timestamp(self):
        directory = self.session(100, legacy=True)
        self.assertEqual(storage.creation_time(json.loads((directory / 'session.json').read_text()), directory), 100)

    def test_local_cleanup_removes_only_generated_videos(self):
        artifact = storage.create_job(self.root)
        for name in ('original.mp4', 'cleaned.mp4', 'cleaning-report.json', 'result.json', 'keep.txt'):
            (artifact / name).write_text('data')
        storage.remove_local_videos(self.root, artifact)
        storage.remove_local_videos(self.root, artifact)
        self.assertEqual({path.name for path in artifact.iterdir()}, {'cleaning-report.json', 'result.json', 'keep.txt'})

    def test_local_cleanup_attempts_both_files_on_partial_failure(self):
        artifact = storage.create_job(self.root)
        for name in ('original.mp4', 'cleaned.mp4'):
            (artifact / name).write_bytes(b'video')
        unlink = Path.unlink
        def remove(path, **kwargs):
            if path.name == 'original.mp4':
                raise PermissionError('denied')
            return unlink(path, **kwargs)
        with mock.patch.object(Path, 'unlink', new=remove), self.assertRaisesRegex(RuntimeError, 'denied'):
            storage.remove_local_videos(self.root, artifact)
        self.assertTrue((artifact / 'original.mp4').exists())
        self.assertFalse((artifact / 'cleaned.mp4').exists())
