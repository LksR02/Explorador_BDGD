import json
from pathlib import Path
import secrets
import shutil
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from bdgd_aneel_manager.managed_database import (
    POSTGIS_URLS, DatabaseError, ManagedDatabase, PreparationCancelled,
    atomic_text, checksum, extract_runtime, move_folder,
)


class ManagedDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[3] / 'logs' / ('db-unit-' + secrets.token_hex(6))
        self.root.mkdir(parents=True)
        self.manager = ManagedDatabase(self.root, passfile=self.root / 'client/pgpass.conf')

    def tearDown(self):
        # This unique fixture path is verified inside the workspace logs folder.
        self.assertTrue(self.root.resolve().is_relative_to(Path(__file__).resolve().parents[3] / 'logs'))
        shutil.rmtree(self.root)

    def test_zip_traversal_rejected_before_writing(self):
        archive = self.root / 'bad.zip'
        with ZipFile(archive, 'w') as output:
            output.writestr('pgsql/bin/good.exe', b'good')
            output.writestr('pgsql/../../outside.exe', b'bad')
        with self.assertRaises(DatabaseError):
            extract_runtime(archive, self.root / 'extracted', 'postgres')
        self.assertFalse((self.root / 'extracted').exists())

    def test_zip_symlink_rejected(self):
        archive = self.root / 'bad.zip'
        entry = ZipInfo('pgsql/bin/link.exe')
        entry.external_attr = 0o120777 << 16
        with ZipFile(archive, 'w') as output:
            output.writestr(entry, b'/outside')
        with self.assertRaises(DatabaseError):
            extract_runtime(archive, self.root / 'extracted', 'postgres')

    def test_only_server_files_and_licenses_are_extracted(self):
        archive = self.root / 'server.zip'
        with ZipFile(archive, 'w') as output:
            for name in ('bin/postgres.exe', 'lib/postgis-3.dll', 'share/extension/postgis.control', 'LICENSE', 'pgAdmin 4/giant.bin'):
                output.writestr('pgsql/' + name, b'fixture')
        extract_runtime(archive, self.root / 'extracted', 'postgres')
        self.assertTrue((self.root / 'extracted/bin/postgres.exe').exists())
        self.assertTrue((self.root / 'extracted/LICENSE').exists())
        self.assertFalse((self.root / 'extracted/pgAdmin 4').exists())

    def test_cancelled_extraction(self):
        archive = self.root / 'server.zip'
        with ZipFile(archive, 'w') as output:
            output.writestr('pgsql/bin/postgres.exe', b'fixture')
        with self.assertRaises(PreparationCancelled):
            extract_runtime(archive, self.root / 'extracted', 'postgres', lambda: True)

    def test_cached_download_must_match_pin(self):
        cache = self.root / 'downloads'
        cache.mkdir()
        (cache / 'runtime.zip').write_bytes(b'tampered')
        source = self.root / 'official.zip'
        source.write_bytes(b'official')
        downloaded = self.manager._download((source.as_uri(),), 'runtime.zip', checksum(source))
        self.assertEqual(downloaded.read_bytes(), b'official')

    def test_mismatched_download_is_never_installed(self):
        source = self.root / 'wrong.zip'
        source.write_bytes(b'wrong')
        with self.assertRaises(DatabaseError):
            self.manager._download((source.as_uri(),), 'runtime.zip', '0' * 64)
        self.assertFalse((self.root / 'downloads/runtime.zip').exists())

    def test_package_moved_by_the_publisher_is_found_in_the_other_folder(self):
        source = self.root / 'official.zip'
        source.write_bytes(b'official')
        real, asked = urllib.request.urlopen, []

        def publisher(request, timeout):
            asked.append(request.full_url)
            if '/archive/' in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 404, 'Not Found', {}, None)
            return real(source.as_uri())

        with patch('bdgd_aneel_manager.managed_database.urllib.request.urlopen', publisher):
            self.manager._download(POSTGIS_URLS, 'postgis.zip', checksum(source))
        self.assertEqual(len(asked), 3)
        self.assertEqual(len(set(POSTGIS_URLS)), 4)

    def test_download_failures_blame_the_right_cause(self):
        source = self.root / 'wrong.zip'
        source.write_bytes(b'wrong')
        missing = urllib.error.HTTPError('https://x', 404, 'Not Found', {}, None)
        for effect, expected in (([missing, missing], 'não oferece mais'), ([missing, TimeoutError()], 'Verifique a internet')):
            with self.subTest(expected), patch('bdgd_aneel_manager.managed_database.urllib.request.urlopen', side_effect=effect), \
                    self.assertRaisesRegex(DatabaseError, expected):
                self.manager._download(('https://x', 'https://y'), 'runtime.zip', '0' * 64)
        with self.assertRaisesRegex(DatabaseError, 'integridade'):
            self.manager._download((source.as_uri(),), 'runtime.zip', '0' * 64)

    def test_folder_held_by_an_antivirus_is_moved_when_released(self):
        source, real, attempts = self.root / 'novo', Path.rename, []
        source.mkdir()

        def rename(path, target):
            attempts.append(target)
            if len(attempts) < 3:
                raise PermissionError(5, 'Access is denied')
            return real(path, target)

        with patch.object(Path, 'rename', rename), patch('bdgd_aneel_manager.managed_database.time.sleep'):
            move_folder(source, self.root / 'final')
        self.assertTrue((self.root / 'final').is_dir())
        with patch.object(Path, 'rename', side_effect=PermissionError(5, 'x')), self.assertRaisesRegex(DatabaseError, 'antivírus'):
            move_folder(self.root / 'final', source, seconds=0)

    def installed(self):
        """A stand-in for an installed cluster; the server itself is replaced by the caller."""
        self.manager.state = self.manager._load_state()
        data = Path(self.manager.state['data'])
        for name, content in (('PG_VERSION', '17'), ('base/1/100', 'linhas' * 5000), ('postmaster.pid', '1')):
            atomic_text(data / name, content)
        for name in ('pg_tblspc', 'pg_notify'):
            (data / name).mkdir()
        self.manager._save_state()
        return data

    def moving(self, contents):
        return (patch.object(self.manager, '_start'), patch.object(self.manager, '_stop'), patch.object(self.manager, '_protect_directory'),
                patch.object(self.manager, '_contents', side_effect=contents))

    def test_database_moves_only_after_the_copy_is_proved(self):
        data, other = self.installed(), self.root / 'outra unidade'
        start, stop, protect, contents = self.moving(['a|1', 'a|1'])
        with start, stop, protect, contents:
            result = self.manager.move(other)
        moved = Path(result['data'])
        self.assertTrue(moved.is_relative_to(other) and (moved / 'pg_notify').is_dir())
        self.assertEqual((moved / 'base/1/100').read_text(), (data / 'base/1/100').read_text())
        self.assertFalse((moved / 'postmaster.pid').exists())
        place = ManagedDatabase(self.root).location()
        self.assertEqual((place['data'], place['previous'], place['legacy'], place['host']), (str(moved), str(data), False, '127.0.0.1'))
        self.assertTrue((data / 'PG_VERSION').exists())  # Deleted only when the user asks.
        shutil.rmtree(moved)  # The drive is unplugged: never create an empty database in its place.
        again = ManagedDatabase(self.root)
        again.state = again._load_state()
        with patch.object(again, '_command') as command, self.assertRaisesRegex(DatabaseError, 'não está acessível'):
            again._initialize()
        command.assert_not_called()

    def test_failed_move_keeps_the_database_where_it_was(self):
        data = self.installed()
        for problem in ('contents', 'cancelled'):
            other = self.root / problem
            start, stop, protect, contents = self.moving(['a|1', 'a|0'])
            self.manager.cancelled = (lambda: (other / 'ExploradorBDGD/postgres/data.movendo').exists()) if problem == 'cancelled' else lambda: False
            with self.subTest(problem), start, stop, protect, contents, self.assertRaisesRegex(DatabaseError, 'continua em'):
                self.manager.move(other)
            self.assertEqual(ManagedDatabase(self.root).location()['data'], str(data))
            self.assertEqual([path for path in other.rglob('*') if path.is_file()], [])

    def test_unsafe_destinations_are_refused_before_stopping_anything(self):
        data = self.installed()
        atomic_text(self.root / 'cheia/ExploradorBDGD/postgres/data/arquivo', 'de outra pessoa')
        for folder, reason in ((data / 'x', 'já está'), (self.root / 'cheia', 'Já existe conteúdo'), ('Z:/inexistente', 'unidade interna')):
            with self.subTest(reason), patch.object(self.manager, '_stop') as stop, self.assertRaisesRegex(DatabaseError, reason):
                self.manager.move(folder)
            stop.assert_not_called()

    def test_invalid_state_preserves_data(self):
        marker = self.root / 'data/keep'
        atomic_text(marker, 'precious')
        atomic_text(self.root / 'state.json', '{bad json')
        with self.assertRaises(DatabaseError):
            self.manager._load_state()
        self.assertEqual(marker.read_text(), 'precious')

    def test_wrong_cluster_major_is_never_reinitialized(self):
        self.manager.state = self.manager._load_state()
        atomic_text(Path(self.manager.state['data']) / 'PG_VERSION', '16')
        with patch.object(self.manager, '_command') as command:
            with self.assertRaises(DatabaseError):
                self.manager._initialize()
            command.assert_not_called()

    def test_passfile_preserves_existing_connections_and_is_idempotent(self):
        self.manager.state = self.manager._load_state()
        atomic_text(self.manager.state['password_file'], 'test:password\\value')
        atomic_text(self.manager.passfile, 'remote:5432:other:someone:original\n')
        self.manager._register_passfile()
        content = self.manager.passfile.read_text()
        self.assertIn('remote:5432:other:someone:original\n', content)
        self.assertIn('test\\:password\\\\value', content)
        self.manager._register_passfile()
        self.assertEqual(self.manager.passfile.read_text(), content)
        self.manager._save_state()
        self.assertNotIn('test:password', (self.root / 'state.json').read_text())

    def test_command_errors_do_not_disclose_credentials(self):
        self.manager.state = self.manager._load_state()
        from subprocess import CompletedProcess
        with patch('bdgd_aneel_manager.managed_database.subprocess.run', return_value=CompletedProcess([], 1, b'password=secret')):
            with self.assertRaises(DatabaseError) as error:
                self.manager._command('psql', [])
        self.assertNotIn('secret', str(error.exception))

    def test_pg_ctl_does_not_capture_a_server_inherited_pipe(self):
        self.manager.state = self.manager._load_state()
        from subprocess import CompletedProcess, DEVNULL
        with patch('bdgd_aneel_manager.managed_database.subprocess.run', return_value=CompletedProcess([], 0, None)) as run:
            self.assertEqual(self.manager._command('pg_ctl', ['status']), (0, ''))
        self.assertEqual(run.call_args.kwargs['stdout'], DEVNULL)

    def test_explicit_test_root_does_not_adopt_production_cluster(self):
        state = self.manager._load_state()
        self.assertFalse(state['legacy'])
        self.assertTrue(Path(state['data']).is_relative_to(self.root))
