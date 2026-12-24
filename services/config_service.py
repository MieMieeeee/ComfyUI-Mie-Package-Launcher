from pathlib import Path
from typing import Any
from services.interfaces import IConfigService
from config.manager import ConfigManager


class ConfigService(IConfigService):
    def __init__(self, config_file: Path, logger=None, *, manager: ConfigManager | None = None):
        # The GUI has already loaded and migrated its config. All writers must
        # share that state instead of saving a second, stale snapshot.
        if manager is not None:
            self.cm = manager
        else:
            self.cm = ConfigManager(config_file, logger)
            self.cm.load_config()

    def load(self) -> dict:
        return self.cm.load_config()

    def save(self, data: dict | None = None) -> dict:
        self.cm.save_config(data)
        return self.cm.get_config()

    def get(self, key_path: str, default: Any = None) -> Any:
        return self.cm.get(key_path, default)

    def set(self, key_path: str, value: Any) -> None:
        self.cm.set(key_path, value)

    def update_launch_options(self, **kwargs) -> None:
        self.cm.update_launch_options(**kwargs)

    def update_proxy_settings(self, **kwargs) -> None:
        self.cm.update_proxy_settings(**kwargs)

    def get_config(self) -> dict:
        return self.cm.get_config()
