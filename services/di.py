from pathlib import Path
from config.manager import ConfigManager
from services.process_service import ProcessService
from services.version_service import VersionService
from services.config_service import ConfigService
from services.update_service import UpdateService
from services.git_service import GitService
from services.network_service import NetworkService
from services.runtime_service import RuntimeService
from services.announcement_service import AnnouncementService
from services.startup_service import StartupService
from services.model_path_service import ModelPathService
from services.model_service import ModelService
from services.launcher_update_service import LauncherUpdateService
from services.plugin_service import PluginService
from services.package_update_service import PackageUpdateService
from services.pip_service import PipService


class ServiceContainer:
    def __init__(self, process: ProcessService, version: VersionService, config: ConfigService,
                 update: UpdateService, git: GitService, network: NetworkService, runtime: RuntimeService, announcement: AnnouncementService, startup: StartupService, model_path: ModelPathService, model: ModelService, launcher_update: LauncherUpdateService, plugins: PluginService, package: PackageUpdateService, pip: PipService):
        self.process = process
        self.version = version
        self.config = config
        self.update = update
        self.git = git
        self.network = network
        self.runtime = runtime
        self.announcement = announcement
        self.startup = startup
        self.model_path = model_path
        self.model = model
        self.launcher_update = launcher_update
        self.plugins = plugins
        self.package = package
        self.pip = pip

    @classmethod
    def from_app(cls, app):
        manager = getattr(app, "config_manager", None)
        try:
            cfg_file = Path(manager.config_file)
        except Exception:
            try:
                cfg_file = Path.cwd() / "launcher" / "config.json"
            except Exception:
                cfg_file = Path("launcher/config.json")
        return cls(
            process=ProcessService(app),
            version=VersionService(app),
            config=ConfigService(cfg_file, getattr(app, 'logger', None),
                                 manager=manager if isinstance(manager, ConfigManager) else None),
            update=UpdateService(app),
            git=GitService(app),
            network=NetworkService(app),
            runtime=RuntimeService(app),
            announcement=AnnouncementService(app),
            startup=StartupService(app),
            model_path=ModelPathService(app),
            model=ModelService(app),
            launcher_update=LauncherUpdateService(app),
            plugins=PluginService(app),
            package=PackageUpdateService(app),
            pip=PipService(app),
        )
