"""State of the assistant and the work it does in the background.

The panel only shows what is here.  Every slow or blocking action (preparing a
base, asking an AI, signing in) runs in a :class:`Task` thread.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from qgis.core import Qgis, QgsDataSourceUri, QgsMessageLog, QgsProviderRegistry
from qgis.PyQt.QtCore import QCoreApplication, QObject, QSettings, QThread, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices

from ..managed_database import CONNECTION_NAME, DatabaseError, ManagedDatabase, default_root
from ..storage import DEFAULT_STORAGE, STORAGE_SETTING
from .agent import Conversation
from .all_bases import AllBases
from .history import History
from .http_client import ApiError, Cancellation, HttpClient
from .ibge import load_activities
from .local_base import BaseError, Cancelled, LocalEngine, QueryFailed, discover_bases
from .map_layers import InterfaceCalls, MapServices
from .mcp_server import DEFAULT_PORT, McpServer
from .postgres_base import PostgresEngine
from .providers import PROVIDERS, create
from .providers.catalog import connected
from .secret_store import SecretStore, app_folder
from .sign_in import ChatGPTAccount, openrouter_sign_in
from .sql_guard import QueryRejected
from .tools import Toolbox
from .workspace import Workspace

SETTINGS = 'bdgd_aneel_manager/assistant/'
EXPECTED = (ApiError, BaseError, Cancelled, QueryFailed, QueryRejected)


def log(message, level=Qgis.MessageLevel.Info):
    QgsMessageLog.logMessage(message, 'Explorador BDGD', level)


def qgis_proxy():
    """Proxy set in QGIS options, or None to follow the operating system."""
    settings = QSettings()
    if not settings.value('proxy/proxyEnabled', False, type=bool):
        return None
    if settings.value('proxy/proxyType', '') not in ('HttpProxy', 'HttpCachingProxy'):
        return None
    host = settings.value('proxy/proxyHost', '')
    if not host:
        return None
    user, password = settings.value('proxy/proxyUser', ''), settings.value('proxy/proxyPassword', '')
    access = ''
    if user:
        access = f'{bytes(QUrl.toPercentEncoding(user)).decode()}:{bytes(QUrl.toPercentEncoding(password)).decode()}@'
    return f'http://{access}{host}:{settings.value("proxy/proxyPort", "") or 8080}'


class Task(QThread):
    """Runs ``function(task)`` away from the interface."""
    progress = pyqtSignal(str, int)
    reported = pyqtSignal(str, object)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(object)

    def __init__(self, function):
        # Owned by the application: closing the panel must not destroy a running thread.
        super().__init__(QCoreApplication.instance())
        self._function, self.cancellation = function, Cancellation()

    def run(self):
        try:
            result = self._function(self)
        except EXPECTED as error:
            self.failed.emit(error)
        except Exception as error:
            # Type only: messages of unexpected errors may carry addresses or data.
            log(f'Assistente BDGD: falha inesperada ({type(error).__name__}).', Qgis.MessageLevel.Warning)
            self.failed.emit(BaseError('Algo não funcionou como esperado. Tente novamente; se persistir, relate o problema em '
                                       'github.com/LksR02/Explorador_BDGD/issues.'))
        else:
            self.succeeded.emit(result)


class AssistantController(QObject):
    changed = pyqtSignal()  # Bases, AI or model.
    preparing = pyqtSignal(str, int)
    prepared = pyqtSignal()
    preparationFailed = pyqtSignal(object)
    conversationReplaced = pyqtSignal()
    externalCall = pyqtSignal(str, bool)

    def __init__(self, iface, version='0', folder=None, parent=None):
        super().__init__(parent)
        self.iface, self.version, self.settings = iface, version, QSettings()
        self.folder = Path(folder) if folder else app_folder()
        self.store, self.history = SecretStore(self.folder / 'credenciais'), History(self.folder / 'conversas')
        self.http = HttpClient(qgis_proxy())
        self.workspace = Workspace()
        self.calls = InterfaceCalls(self)
        self.map = MapServices(iface, self.calls, self.database_uri, self, lambda: self.carto_key)
        self.toolbox = Toolbox(self.workspace, self.map, lambda: self._storage)
        self.server = McpServer(self.toolbox, version, self.folder, self.store, self._external)
        self.tasks, self._provider, self._provider_key = set(), None, None
        self.preparation, self.pending, self.database_problem = None, [], ''
        self._storage, self._effort = self.storage, self._saved_effort()  # Plain values: worker threads read them.
        self.new_conversation()
        QCoreApplication.instance().aboutToQuit.connect(self.shutdown)

    # ------------------------------------------------------------- settings
    def value(self, name, default=''):
        return self.settings.value(SETTINGS + name, default)

    def set_value(self, name, value):
        self.settings.setValue(SETTINGS + name, value)

    @property
    def carto_key(self):
        """Key the user asked CARTO for; without it another light base map is used."""
        return (self.store.get('carto') or {}).get('key', '')

    def set_carto_key(self, key):
        self.store.set('carto', {'key': key}) if key else self.store.delete('carto')

    @property
    def storage(self):
        return self.settings.value(STORAGE_SETTING, DEFAULT_STORAGE) or DEFAULT_STORAGE

    # ---------------------------------------------------------------- tasks
    def start(self, function, succeeded=None, failed=None, progress=None, reported=None):
        task = Task(function)
        for signal, slot in ((task.succeeded, succeeded), (task.failed, failed), (task.progress, progress), (task.reported, reported)):
            if slot is not None:
                signal.connect(slot)
        task.finished.connect(lambda: self._forget(task))
        self.tasks.add(task)
        task.start()
        return task

    def _forget(self, task):
        self.tasks.discard(task)
        task.deleteLater()

    def shutdown(self):
        """Stop everything; called when the plugin is unloaded or QGIS closes."""
        self.calls.close()
        for task in list(self.tasks):
            task.cancellation.cancel()
        engine = self.workspace.engine
        if engine is not None:
            engine.interrupt()
        for task in list(self.tasks):
            task.wait(8000)
        self.server.stop()
        self.map.close()
        self.workspace.close()

    # ---------------------------------------------------------------- bases
    def _municipalities(self):
        """Official names from IBGE, reusing the cache of the plugin's analyses."""
        from ..analyses.demand_mvp import load_ibge_municipalities
        try:
            return load_ibge_municipalities(Path(self.storage) / '_cache' / 'municipios_ibge.json')[0]
        except (RuntimeError, OSError):
            return {}  # Codes remain usable without the names.

    def refresh_bases(self, connection=None):
        """Offer everything there is: schemas of PostgreSQL and downloaded files."""
        self._storage = self.storage
        if connection and connection != self.connection:
            self.set_value('conexao', connection)
        if self.preparation is not None:
            self.preparation.cancellation.cancel()
        open_database, storage = self._database(), self.storage

        def work(task):
            names, imported, self.database_problem = self._municipalities(), None, ''
            activities = load_activities(Path(storage) / '_cache' / 'cnae_ibge.json')
            if open_database is not None:
                try:
                    imported = PostgresEngine.of_database(open_database(task), names, activities)
                except BaseError as error:  # The downloaded files remain available.
                    self.database_problem = str(error)
                    log(f'Assistente BDGD: {error}', Qgis.MessageLevel.Warning)
            schemas = imported.bases if imported else {}
            files = [base for base in discover_bases(storage) if base.schema not in schemas]
            local = LocalEngine(files, names, self.preparing.emit, activities) if files else None
            if not imported and not local:
                return None
            everything = AllBases(imported, local)
            everything.check_years(task.cancellation)
            return everything

        def ready(engine):
            if self.preparation is not task:  # A newer request replaced this one.
                self._retire(engine)
                return
            self.preparation = None
            current = self.workspace.engine
            if engine is not None and current is not None and engine.signature == current.signature:
                self._retire(engine)
            elif engine is not None or current is not None:
                self._retire(self.workspace.activate(engine))
            self.prepared.emit()
            self.changed.emit()
            self._prepare_pending()

        task = self.preparation = self.start(work, ready, lambda error: self._preparation_failed(task, error), self.preparing.emit)

    def _retire(self, engine):
        """Close away from the interface: a question may still be reading from it."""
        if engine is not None:
            threading.Thread(target=engine.close, daemon=True).start()

    def _preparation_failed(self, task, error):
        if self.preparation is task:
            self.preparation = None
            self.preparationFailed.emit(error)

    def prepare_local(self, names):
        """Prepare downloads now, so that the first question about them is quick."""
        self.pending += [name.lower() for name in names if name.lower() not in self.pending]
        self.refresh_bases()

    def _prepare_pending(self):
        engine, schemas = self.workspace.engine, self.pending
        self.pending = []
        schemas = [schema for schema in schemas if engine is not None and schema in engine.bases]
        if not schemas:
            return

        def work(task):
            for schema in schemas:
                engine.prepare(schema, task.cancellation)

        def done(_result):
            if self.preparation is task:
                self.preparation = None
            self.prepared.emit()
            self.changed.emit()

        task = self.preparation = self.start(work, done, lambda error: self._preparation_failed(task, error))

    @property
    def connection(self):
        """The database shown in the plugin's PostgreSQL page; its own by default."""
        return self.value('conexao') or CONNECTION_NAME

    def _database(self):
        """Function that returns the connection string, starting the plugin's own server; None without a database."""
        if self.connection == CONNECTION_NAME:
            legacy = self.settings.value('bdgd_aneel_manager/ui/database_legacy_root', '') or None
            if not legacy and not (default_root() / 'state.json').exists():
                return None  # Installing it is the user's choice, made when importing.

            def start(task):
                try:
                    ready = ManagedDatabase(legacy_root=legacy, cancelled=task.cancellation).prepare()
                except DatabaseError as error:
                    raise BaseError(str(error)) from None
                return f"host={ready['host']} port={ready['port']} dbname={ready['database']} user={ready['username']} connect_timeout=8"

            return start
        try:
            uri = QgsDataSourceUri(QgsProviderRegistry.instance().providerMetadata('postgres').findConnection(self.connection).uri())
            uri.setParam('connect_timeout', '8')
            information = uri.connectionInfo(True)
        except Exception:
            return None  # Removed from QGIS.
        return lambda _task: information

    def database_uri(self):
        """Address for map layers: as saved in QGIS, so that no password is written to a project."""
        try:
            return QgsProviderRegistry.instance().providerMetadata('postgres').findConnection(self.connection).uri()
        except Exception:
            state = ManagedDatabase().location()
            if self.connection != CONNECTION_NAME or not state:
                raise BaseError('A conexão do PostgreSQL não está mais salva no QGIS.') from None
            uri = QgsDataSourceUri()
            uri.setConnection(state['host'], str(state['port']), state['database'], state['username'], '')
            return uri.uri(False)

    def resume(self):
        """Open every base, and the access for other AI programs if the user left it on."""
        self.refresh_bases()
        self._complete_model()
        if self.mcp_enabled:
            try:
                self.set_mcp(True)
            except OSError:
                log('Assistente BDGD: a conexão para outras IAs não pôde ser ativada.', Qgis.MessageLevel.Warning)

    # ------------------------------------------------------------------- AI
    @property
    def provider_key(self):
        key = self.value('ia')
        return key if key in PROVIDERS and connected(key, self.store) else ''

    @property
    def model(self):
        return self.value(f'modelo/{self.provider_key}') if self.provider_key else ''

    @property
    def model_label(self):
        return self.value(f'modelo_nome/{self.provider_key}') or self.model

    @property
    def traits(self):
        """What is known about the model in use: accepted effort levels, its default and whether it sees images."""
        try:
            return json.loads(self.value(f'modelo_dados/{self.provider_key}') or '{}') if self.provider_key else {}
        except ValueError:
            return {}

    def use_model(self, key, model, effort=None):
        """Choose the AI service and model, and optionally the effort, for the next questions."""
        self.set_value('ia', key)
        self.set_value(f'modelo/{key}', model.id)
        self.set_value(f'modelo_nome/{key}', model.label)
        self.set_value(f'modelo_dados/{key}', json.dumps({name: model.traits[name] for name in ('efforts', 'effort', 'vision') if name in model.traits}))
        if effort is not None:
            self.set_value(f'esforco/{key}', effort)
        self._provider, self._effort = None, self._saved_effort()
        self.changed.emit()

    def _complete_model(self):
        """A model chosen in an earlier version has no levels saved: ask the service once."""
        key, model = self.provider_key, self.model
        if not (key and model) or self.traits:
            return

        def loaded(models):
            found = next((item for item in models if item.id == model), None)
            if found is not None and found.traits and (key, model) == (self.provider_key, self.model):
                self.use_model(key, found)

        self.list_models(key, loaded, lambda _error: None)

    # Reasoning effort -------------------------------------------------------
    @property
    def efforts(self):
        """Levels the model in use accepts; empty when it has no such control."""
        return self.traits.get('efforts', [])

    def _saved_effort(self):
        chosen = self.value(f'esforco/{self.provider_key}') if self.provider_key else ''
        return chosen if chosen in self.efforts else ''

    @property
    def effort(self):
        """Level chosen by the user; empty to follow the model's own default."""
        return self._effort

    def set_effort(self, level):
        """Takes effect on the next step, even of an answer in progress."""
        self.set_value(f'esforco/{self.provider_key}', level)
        self._effort = self._saved_effort()
        self.changed.emit()

    def provider(self):
        if self._provider is None or self._provider_key != self.provider_key:
            self._provider_key = self.provider_key
            self._provider = create(self._provider_key, self.store, self.http)
        return self._provider

    def save_credential(self, key, values):
        self.store.set(f'ia_{key}', values)
        self._provider = None

    def list_models(self, key, succeeded, failed):
        return self.start(lambda task: create(key, self.store, self.http).models(), succeeded, failed)

    def sign_in(self, key, succeeded, failed, another=False):
        """Browser sign-in; ``succeeded`` receives True when it is the first one."""
        def work(task):
            def browser(address):
                self.calls.run(lambda: QDesktopServices.openUrl(QUrl(address)))
            if key == 'chatgpt':
                return ChatGPTAccount(self.store, self.http).sign_in(browser, task.cancellation, another)
            self.store.set(f'ia_{key}', {'key': openrouter_sign_in(self.http, browser, task.cancellation)})
            return False

        return self.start(work, succeeded, failed)

    def disconnect_ai(self, key, succeeded=None):
        """Forget a credential; ends the session at the service when it has one."""
        self._provider = None

        def work(_task):
            if key == 'chatgpt':
                return ChatGPTAccount(self.store, self.http).sign_out()
            self.store.delete(f'ia_{key}')
            return True

        def done(confirmed):
            self.changed.emit()
            if succeeded:
                succeeded(confirmed)

        return self.start(work, done)

    # --------------------------------------------------------- conversation
    def new_conversation(self):
        self.identifier = self.history.new_identifier()
        self.conversation = Conversation(self.workspace, self.toolbox)
        self._provider = None
        self.conversationReplaced.emit()

    def open_conversation(self, identifier):
        exchanges, _bases = self.history.load(identifier)
        self.new_conversation()
        self.identifier, self.conversation.exchanges = identifier, exchanges
        self.conversationReplaced.emit()

    def delete_conversation(self):
        self.history.delete(self.identifier)
        self.new_conversation()

    def ask(self, question, mode, reported, succeeded, failed):
        conversation, provider, model, identifier = self.conversation, self.provider(), self.model, self.identifier
        provider.vision = bool(self.traits.get('vision'))
        bases = [base.name for base in self.workspace.engine.bases.values()] if self.workspace.engine else []

        def work(task):
            conversation.use(provider)
            exchange = conversation.ask(question, model, mode, task.reported.emit, task.cancellation, lambda: self._effort)
            try:
                self.history.save(identifier, conversation.exchanges, bases)
            except OSError:
                log('Assistente BDGD: a conversa não pôde ser salva.', Qgis.MessageLevel.Warning)
            return exchange

        return self.start(work, succeeded, failed, reported=reported)

    # ------------------------------------------------------------ external AI
    def _external(self, name, _arguments, outcome):
        self.externalCall.emit(name, outcome.error)  # Delivered in the interface thread.

    @property
    def mcp_enabled(self):
        return self.settings.value(SETTINGS + 'mcp_ativo', False, type=bool)

    def set_mcp(self, enabled):
        self.set_value('mcp_ativo', enabled)
        if enabled:
            saved = int(self.value('mcp_porta', 0) or 0)
            self.server.start(saved or DEFAULT_PORT)
            if not saved:  # A second QGIS on another port must not change the first one's address.
                self.set_value('mcp_porta', self.server.port)
        else:
            self.server.stop()
        self.changed.emit()
