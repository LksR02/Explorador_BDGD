"""Keep database preparation off the QGIS interface thread."""
from qgis.PyQt.QtCore import QThread, pyqtSignal
from qgis.core import QgsApplication

from .managed_database import ManagedDatabase, DatabaseError
from .postgres_import import ImportFailed, PostgresImporter


class DatabasePreparationThread(QThread):
    progress = pyqtSignal(str, int)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, legacy_root=None):
        # Closing/unloading a dialog must not destroy a running QThread.
        super().__init__(QgsApplication.instance())
        self.legacy_root = legacy_root
        QgsApplication.instance().aboutToQuit.connect(self.shutdown)

    def run(self):
        try:
            database = ManagedDatabase(legacy_root=self.legacy_root,
                                       progress=self.progress.emit,
                                       cancelled=self.isInterruptionRequested)
            self.succeeded.emit(database.prepare())
        except DatabaseError as exc:
            self.failed.emit(str(exc))
        except Exception:
            # No raw command output, paths or passwords in UI error messages.
            self.failed.emit('Não foi possível preparar o banco local. Os dados foram preservados. Tente novamente.')

    def shutdown(self):
        self.requestInterruption()
        self.wait()


class MoveThread(QThread):
    """Moves the database to ``folder`` or, without one, deletes the copy left behind."""
    progress = pyqtSignal(str, int)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, folder=None):
        super().__init__(QgsApplication.instance())
        self.folder = folder
        QgsApplication.instance().aboutToQuit.connect(self.shutdown)

    def run(self):
        try:
            database = ManagedDatabase(progress=self.progress.emit, cancelled=self.isInterruptionRequested)
            self.succeeded.emit(database.move(self.folder) if self.folder else database.delete_previous())
        except DatabaseError as error:
            self.failed.emit(str(error))
        except Exception:
            self.failed.emit('A operação não foi concluída. O banco em uso não foi alterado.')

    def shutdown(self):
        self.requestInterruption()
        self.wait()


class ImportThread(QThread):
    """Imports downloaded bases into PostgreSQL."""
    progress = pyqtSignal(str, int)
    succeeded = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, connection_info, bases):
        super().__init__(QgsApplication.instance())
        self.connection_info, self.bases = connection_info, list(bases)
        QgsApplication.instance().aboutToQuit.connect(self.shutdown)

    def run(self):
        results = []
        try:
            importer = PostgresImporter(self.connection_info, self.progress.emit, self.isInterruptionRequested)
            for name, gdb in self.bases:
                results.append(importer.import_base(name, gdb))
            self.succeeded.emit(results)
        except ImportFailed as error:
            done = f" Já concluídas: {len(results)}." if results else ""
            self.failed.emit(str(error) + done)
        except Exception:
            self.failed.emit("A importação falhou de forma inesperada. Nada foi alterado na base.")

    def shutdown(self):
        self.requestInterruption()
        self.wait()


class CopiesThread(QThread):
    """Deletes the dev copies left by version 0.22."""
    progress = pyqtSignal(str, int)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, connection_info):
        super().__init__(QgsApplication.instance())
        self.connection_info = connection_info
        QgsApplication.instance().aboutToQuit.connect(self.shutdown)

    def run(self):
        try:
            self.succeeded.emit(PostgresImporter(self.connection_info, self.progress.emit, self.isInterruptionRequested).delete_copies())
        except ImportFailed as error:
            self.failed.emit(str(error))
        except Exception:
            self.failed.emit("As cópias não foram apagadas. As bases não foram alteradas.")

    def shutdown(self):
        self.requestInterruption()
        self.wait()
