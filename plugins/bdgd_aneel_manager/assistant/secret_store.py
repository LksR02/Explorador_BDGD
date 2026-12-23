"""Credentials kept on this computer, outside QGIS settings and projects.

Windows: each value is encrypted by the operating system for the current user
(DPAPI), so a copied file is useless on another account or computer.
Other systems: files readable only by their owner.  Nothing here is logged.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ENTROPY = b'ExploradorBDGD/assistente'


def app_folder():
    """Same per-user folder the plugin already uses for its local database."""
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'ExploradorBDGD'
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Application Support/ExploradorBDGD'
    return Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / 'ExploradorBDGD'


def _dpapi(data, protect):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_char))]

    def blob(value):
        buffer = ctypes.create_string_buffer(value, len(value))
        return Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer

    source, _keep = blob(data)
    entropy, _keep_entropy = blob(ENTROPY)
    result = Blob()
    crypt32, kernel32 = ctypes.WinDLL('crypt32', use_last_error=True), ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    no_prompt = 0x1
    if not function(ctypes.byref(source), None, ctypes.byref(entropy), None, None, no_prompt, ctypes.byref(result)):
        raise OSError('O Windows não conseguiu proteger ou ler a credencial.')
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel32.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


class SecretStore:
    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else app_folder() / 'credenciais'

    def _path(self, name):
        if not re.fullmatch(r'[a-z0-9_]{1,40}', name):
            raise ValueError('Nome de credencial inválido.')
        return self.folder / f'{name}.bin'

    def get(self, name, default=None):
        """Return the stored value, or ``default`` when absent or unreadable."""
        try:
            data = self._path(name).read_bytes()
            if os.name == 'nt':
                data = _dpapi(data, protect=False)
            return json.loads(data.decode('utf-8'))
        except (OSError, ValueError):
            return default

    def set(self, name, value):
        path = self._path(name)
        self.folder.mkdir(parents=True, exist_ok=True)
        data = json.dumps(value, ensure_ascii=False).encode('utf-8')
        if os.name == 'nt':
            data = _dpapi(data, protect=True)
        else:
            os.chmod(self.folder, 0o700)
        temporary = path.with_suffix('.tmp')
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(data)
        os.replace(temporary, path)

    def delete(self, name):
        try:
            self._path(name).unlink()
        except OSError:
            pass

    @contextmanager
    def exclusive(self, name, timeout=60):
        """Serialize a change between QGIS windows; the system frees it on a crash."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._path(name).with_suffix('.lock').open('a+b') as handle:
            deadline = time.monotonic() + timeout
            while not _lock(handle, True):
                if time.monotonic() > deadline:
                    raise OSError('Outra janela do QGIS está usando a credencial. Tente novamente.')
                time.sleep(0.1)
            try:
                yield
            finally:
                _lock(handle, False)


def _lock(handle, acquire):
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)
        return True
    except OSError:
        return False
